import logging
from typing import TYPE_CHECKING, cast

from django.db import IntegrityError, transaction
from django.db.models import Prefetch
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_view
from rest_framework import mixins, status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet, ModelViewSet, ReadOnlyModelViewSet

from artifact.models import Artifact
from connector.serializers import AppConnectorSerializer
from conversation.models import Conversation, ConversationMessage, ConversationPurpose, MessageRole
from conversation.serializers import MessageSerializer
from delivery.models import Delivery
from run.models import Run, RunKind, RunLaunch, RunQuerySet, RunStatus, RunTrigger, logs_visible
from run.serializers import RunCancelSerializer, RunSerializer, prefetch_todos
from skill.models import SkillVersion
from user.models import Department
from utils.exceptions import Conflict
from utils.permissions import AppUser, require_permission
from utils.views import SoftDeleteMixin

from . import checks
from .authentication import WebhookAuthentication, WebhookKeyAuthentication, WebhookTaskPermission, read_body
from .dispatch import (
    AlreadyStarted,
    InvalidInputs,
    LaunchIdConflict,
    fix_started_run,
    launched_run,
    receive_webhook,
    rerun_problem,
    start_task_run,
)
from .errors import CannotRun, RunLimitReached, VersionConflict
from .models import (
    BUSINESS_SCOPES,
    TaskAction,
    TaskDefinition,
    TaskDefinitionRevision,
    TaskScope,
    TriggerAuth,
    TriggerBinding,
    TriggerBindingRevision,
    TriggerReceipt,
)
from .serializers import (
    HookErrorSerializer,
    HookReceivedSerializer,
    HookRunSerializer,
    LaunchableTaskSerializer,
    SchedulePreviewSerializer,
    TaskChatLaunchSerializer,
    TaskDefinitionDetailSerializer,
    TaskDefinitionRevisionDetailSerializer,
    TaskDefinitionRevisionSerializer,
    TaskDefinitionSerializer,
    TaskDefinitionUpdateSerializer,
    TaskRunCreateSerializer,
    TaskRunSerializer,
    TaskSkillChoiceSerializer,
    TaskSuspendSerializer,
    TriggerBindingKeySerializer,
    TriggerBindingListSerializer,
    TriggerBindingRevisionSerializer,
    TriggerBindingSerializer,
    TriggerBindingStateSerializer,
    TriggerBindingUpdateSerializer,
    TriggerPreviewSerializer,
    TriggerReceiptSerializer,
)
from .webhook import PayloadError

if TYPE_CHECKING:
    from django_stubs_ext import StrPromise

logger = logging.getLogger(__name__)

CHOICE_PARAMETERS = [
    OpenApiParameter("scope", int, required=True, description="タスクの範囲（1：個人、2：部門、3：全社、4：システム）"),
    OpenApiParameter("department", str, description="部門のID（部門の範囲のとき）"),
    OpenApiParameter("search", str, description="名前の一部"),
]

VERSION_CHANGED = _("画面を開いた後に、タスクの版が変わりました。最新の状態を読み込んでから実行してください")

CONFLICT = OpenApiResponse(description="他の変更と競合した（編集を始めた後に、他の人が版を作った）")


class TaskFilter(filters.FilterSet):
    name = filters.CharFilter(label=_("名前"), lookup_expr="icontains")
    scope = filters.ChoiceFilter(label=_("範囲"), choices=TaskScope.choices)
    department = filters.CharFilter(label=_("部門"), field_name="department__uid")

    class Meta:
        model = TaskDefinition
        fields = ["name", "scope", "department", "suspended"]


# 手動実行のmultipart/form-data。ファイルのフィールドの名前は項目の名前なので、名前を決めずに書く
TASK_RUN_MULTIPART = {
    "type": "object",
    "properties": {
        "inputs": {
            "type": "string",
            "description": "ファイル以外の入力の項目の名前と値（JSONのオブジェクトの文字列）",
        },
    },
    "additionalProperties": {
        "type": "string",
        "format": "binary",
        "description": "型がファイルの項目。フィールドの名前は項目の名前",
    },
}


@extend_schema(description="タスクの一覧・作成・変更・停止・手動実行", tags=["app/task"])
@extend_schema_view(
    create=extend_schema(request=TaskDefinitionSerializer, responses={201: TaskDefinitionDetailSerializer}),
    update=extend_schema(
        request=TaskDefinitionUpdateSerializer, responses={200: TaskDefinitionDetailSerializer, 409: CONFLICT}
    ),
    partial_update=extend_schema(
        request=TaskDefinitionUpdateSerializer, responses={200: TaskDefinitionDetailSerializer, 409: CONFLICT}
    ),
    destroy=extend_schema(description="タスクを削除する。順番待ち・実行中のRunも次の区切りで止まる"),
)
class AppTaskViewSet(mixins.CreateModelMixin, mixins.UpdateModelMixin, mixins.DestroyModelMixin, ReadOnlyModelViewSet):
    """管理できるタスク（authorization.md §5.3）。一覧は個人・部門・全社で、システムのタスクは `scope` で指定したとき
    だけ返す（管理画面の一覧。業務画面には出さない）。定義は管理できる人だけに見せる"""

    permission_classes = [AppUser]
    lookup_field = "uid"
    queryset = TaskDefinition.objects.select_related(
        "owner", "department", "budget_department", "created_by", "current_revision__model_profile__current_version"
    ).prefetch_related("triggers__key_created_by")
    serializer_class = TaskDefinitionSerializer
    filterset_class = TaskFilter
    search_fields = ("name",)
    ordering = ("name", "pk")

    def get_queryset(self):
        qs = super().get_queryset().filter(pk__in=TaskDefinition.objects.manageable_by(self.request.user).values("pk"))
        if self.action == "list" and self.request.query_params.get("scope") != str(TaskScope.SYSTEM):
            qs = qs.filter(scope__in=BUSINESS_SCOPES)
        return qs

    def get_serializer_class(self):
        if self.action in ("update", "partial_update"):
            return TaskDefinitionUpdateSerializer
        if self.action in ("retrieve", "create"):
            return TaskDefinitionDetailSerializer
        return super().get_serializer_class()

    def perform_destroy(self, instance):
        instance.soft_delete(actor=self.request.user)

    def perform_create(self, serializer):
        serializer.save(actor=self.request.user)

    def perform_update(self, serializer):
        serializer.save(actor=self.request.user)

    @extend_schema(
        description="停止する。新しいRunを受け付けず、順番待ち・実行中のRunも次の区切りで止める",
        request=None,
        responses=TaskDefinitionDetailSerializer,
    )
    @action(detail=True, methods=["post"], serializer_class=TaskSuspendSerializer)
    def suspend(self, request, *args, **kwargs):
        return self._set_suspended(request, suspended=True)

    @extend_schema(description="停止を解く", request=None, responses=TaskDefinitionDetailSerializer)
    @action(detail=True, methods=["post"], serializer_class=TaskSuspendSerializer)
    def resume(self, request, *args, **kwargs):
        return self._set_suspended(request, suspended=False)

    @extend_schema(
        description="チャットから起動できるかを切り替える（版を作らない。authorization.md §5.3）。"
        "システムのタスクには付けない",
        request=TaskChatLaunchSerializer,
        responses=TaskDefinitionDetailSerializer,
    )
    @action(detail=True, methods=["post"], url_path="chat_launch", serializer_class=TaskChatLaunchSerializer)
    def chat_launch(self, request, *args, **kwargs):
        serializer = self.get_serializer(instance=self.get_object(), data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def _set_suspended(self, request, *, suspended: bool) -> Response:
        serializer = self.get_serializer(instance=self.get_object(), data={})
        serializer.is_valid(raise_exception=True)
        serializer.save(suspended=suspended, actor=request.user)
        return Response(serializer.data)

    @extend_schema(
        description="タスクの今の版で、手動で実行する（タスクを管理できる人。authorization.md §6）。"
        "入力はタスクの定義で決めた項目だけを受け付け、自由な依頼文は受けない。型がファイルの項目があれば "
        "multipart/form-dataで送る（ファイルは項目の名前で付ける）",
        request={"application/json": TaskRunCreateSerializer, "multipart/form-data": TASK_RUN_MULTIPART},
        parameters=[
            OpenApiParameter(
                "version",
                int,
                description="画面で確かめた版（任意）。今の版と違えば409にし、確かめていない定義では実行しない。"
                "入力の項目の名前と重ならないよう、本文ではなくクエリで送る",
            ),
            OpenApiParameter(
                "from_run",
                str,
                description="再実行の元の実行のID（このタスクの、ログを見られる終わった本番の実行。design.md §11.9）。"
                "型がファイルの項目の値に元の実行でのパス（実行の `inputs` の値）を送ると、同じファイルを渡す。"
                "項目でないファイル（入口の本文等）と予定時刻も引き継ぎ、元の実行が機密なら機密として動かす",
            ),
        ],
        responses={201: RunSerializer, 409: CONFLICT},
    )
    @action(detail=True, methods=["post"], serializer_class=TaskRunCreateSerializer)
    def run(self, request, *args, **kwargs):
        task = self.get_object()
        version = request.query_params.get("version")
        if version is not None and not version.isdigit():
            raise ValidationError({"version": [_("版の番号を指定してください")]})
        source = self._source_run(task)
        if source is not None and (problem := rerun_problem(source)):
            raise ValidationError({"non_field_errors": [problem]})
        # 入力の検証より先にも照合する（古い画面に、今の版に対する入力の誤りを見せない）。受付ではロックして照合し直す
        if version is not None and int(version) != task.version_number:
            raise Conflict(VERSION_CHANGED)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            run = start_task_run(
                task,
                inputs=serializer.validated_data["inputs"],
                actor=request.user,
                launch=RunLaunch.MANUAL,
                expected_version=int(version) if version is not None else None,
                source=source,
            )
        except VersionConflict as exc:
            raise Conflict(VERSION_CHANGED) from exc
        except InvalidInputs as exc:
            raise ValidationError({"inputs": exc.errors}) from exc
        except CannotRun as exc:
            raise ValidationError({"non_field_errors": [str(exc)]}) from exc
        return Response(RunSerializer(run, context=self.get_serializer_context()).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        description="修正チャット（design.md §11.11）でタスクを動かす（タスクを管理できる人。停止中でも動かせる）。"
        "`conversation` を省くと、新しい修正チャットを作る。タスクに固定したものの範囲で動き、実行中の追加の指示と"
        "確認への回答を受け付け、出口へは送らない。入力は手動実行と同じ",
        request={"application/json": TaskRunCreateSerializer, "multipart/form-data": TASK_RUN_MULTIPART},
        parameters=[
            OpenApiParameter(
                "conversation", str, description="動かし直す修正チャットのID（このタスクの、自分の修正チャット）"
            ),
            OpenApiParameter(
                "from_run",
                str,
                description="元の実行のID（実行記録から始める・もう一度動かす。ログを見られる、このタスクのRun）。"
                "型がファイルの項目の値に元の実行でのパス（実行の `inputs` の値）を送ると、同じファイルを渡す。"
                "項目でないファイル（入口の本文等）も引き継ぎ、元の実行が機密なら修正チャットも機密にする",
            ),
            OpenApiParameter(
                "client_request_id",
                str,
                required=True,
                description="画面が要求ごとに作るID（64文字まで）。このタスクの自分の修正チャットで同じIDの要求を"
                "受け付け済みなら、そのRunを返す（応答が失われた後の再送で、二重に動かさない）",
            ),
            OpenApiParameter(
                "version",
                int,
                description="画面で確かめた版（任意）。今の版と違えば409にし、確かめていない定義では動かさない",
            ),
        ],
        responses={201: RunSerializer, 200: RunSerializer, 409: CONFLICT},
    )
    @action(detail=True, methods=["post"], url_path="fix_chat", serializer_class=TaskRunCreateSerializer)
    def fix_chat(self, request, *args, **kwargs):
        task = self.get_object()
        client_request_id = request.query_params.get("client_request_id", "")
        if not client_request_id or len(client_request_id) > 64:
            raise ValidationError({"client_request_id": [_("要求のID（64文字まで）を指定してください")]})
        # 同じ要求の再送には、前に動かしたRunを返す（入力や版を確かめ直さない）
        try:
            existing = fix_started_run(task, request.user, client_request_id)
        except LaunchIdConflict as exc:
            raise Conflict(str(exc)) from exc
        if existing is not None:
            return Response(RunSerializer(existing, context=self.get_serializer_context()).data)
        conversation, source = self._fix_targets(task)
        version = request.query_params.get("version")
        if version is not None and not version.isdigit():
            raise ValidationError({"version": [_("版の番号を指定してください")]})
        if version is not None and int(version) != task.version_number:
            raise Conflict(VERSION_CHANGED)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            run = start_task_run(
                task,
                inputs=serializer.validated_data["inputs"],
                actor=request.user,
                launch=RunLaunch.FIX,
                expected_version=int(version) if version is not None else None,
                conversation=conversation,
                client_request_id=client_request_id,
                source=source,
            )
        except AlreadyStarted as exc:
            return Response(RunSerializer(exc.run, context=self.get_serializer_context()).data)
        except LaunchIdConflict as exc:
            raise Conflict(str(exc)) from exc
        except IntegrityError as exc:
            # 同じ修正チャットで、別のメッセージがこのIDを使っている
            raise Conflict(_("この要求のIDは、別の要求で使われています")) from exc
        except VersionConflict as exc:
            raise Conflict(VERSION_CHANGED) from exc
        except InvalidInputs as exc:
            raise ValidationError({"inputs": exc.errors}) from exc
        except CannotRun as exc:
            raise ValidationError({"non_field_errors": [str(exc)]}) from exc
        return Response(RunSerializer(run, context=self.get_serializer_context()).data, status=status.HTTP_201_CREATED)

    def _fix_targets(self, task: TaskDefinition) -> tuple[Conversation | None, Run | None]:
        """修正チャットで動かすときの、動かし直す修正チャットと元の実行（クエリの conversation・from_run）"""
        conversation = None
        if uid := self.request.query_params.get("conversation"):
            conversations = Conversation.objects.owned_by(self.request.user)
            conversation = get_object_or_404(conversations.filter(task=task), uid=uid)
        return conversation, self._source_run(task)

    def _source_run(self, task: TaskDefinition) -> Run | None:
        """元の実行（クエリの from_run。なければ None）。使えるのは、その実行のログを見られて、今のタスクも管理できる人
        （authorization.md §7.1）"""
        uid = self.request.query_params.get("from_run")
        if not uid:
            return None
        runs = Run.objects.visible_to(self.request.user)
        return get_object_or_404(runs.filter(task=task, trigger=RunTrigger.TASK, kind=RunKind.WORK), uid=uid)

    def _choice_task(self) -> TaskDefinition:
        """候補を求める範囲（クエリの scope・department）の、保存していないタスク。その範囲のタスクを管理できなければ
        403（作成の画面と、管理できるタスクの編集の画面だけで使う）"""
        params = self.request.query_params
        try:
            scope = TaskScope(int(params.get("scope", "")))
        except ValueError:
            raise ValidationError({"scope": [_("範囲を指定してください")]}) from None
        user = self.request.user
        department = None
        if scope == TaskScope.DEPARTMENT:
            department = Department.objects.active().filter(uid=params.get("department", "")).first()
            if department is None:
                raise ValidationError({"department": [_("部門を指定してください")]})
        owner = user if scope == TaskScope.PERSONAL else None
        task = TaskDefinition(scope=scope, owner=owner, department=department)  # type: ignore[misc]
        if not task.can(user, TaskAction.MANAGE):
            raise PermissionDenied(_("この範囲のタスクを管理する権限がありません"))
        return task

    @extend_schema(
        description="タスクの編集画面で選ぶSkillの候補（その範囲のタスクに登録できる、公開中で停止していないもの。"
        "authorization.md §5.4・§7.2）",
        parameters=CHOICE_PARAMETERS,
        responses=TaskSkillChoiceSerializer(many=True),
    )
    @action(detail=False, methods=["get"], url_path="skill_choices", serializer_class=TaskSkillChoiceSerializer)
    def skill_choices(self, request, *args, **kwargs):
        qs = (
            checks.allowed_skills(self._choice_task())
            .select_related("department", "current_version")
            .prefetch_related(Prefetch("versions", queryset=SkillVersion.objects.only("skill_id", "number")))
            .order_by("name", "pk")
        )
        return self._choices(request, qs)

    @extend_schema(
        description="タスクの編集画面で選ぶConnectorの候補（その範囲のタスクに登録できる、有効なもの。"
        "authorization.md §5.4・§7.2）",
        parameters=CHOICE_PARAMETERS,
        responses=AppConnectorSerializer(many=True),
    )
    @action(detail=False, methods=["get"], url_path="connector_choices", serializer_class=AppConnectorSerializer)
    def connector_choices(self, request, *args, **kwargs):
        qs = (
            checks.allowed_connectors(self._choice_task())
            .select_related("department", "current_version", "connection")
            .order_by("name", "pk")
        )
        return self._choices(request, qs)

    def _choices(self, request, qs) -> Response:
        if name := request.query_params.get("search"):
            qs = qs.filter(name__icontains=name)
        page = self.paginate_queryset(qs)
        serializer = self.get_serializer(page, many=True)
        return self.get_paginated_response(serializer.data)


@extend_schema(
    description="チャットから起動できるタスク（会話の入力欄の `/` の候補）と、チャットからの起動"
    "（authorization.md §5.3・§6）",
    tags=["app/launchable_task"],
)
class AppLaunchableTaskViewSet(ReadOnlyModelViewSet):
    permission_classes = [AppUser]
    lookup_field = "uid"
    queryset = TaskDefinition.objects.none()
    serializer_class = LaunchableTaskSerializer
    filterset_fields = ["scope"]
    search_fields = ["name"]
    ordering = ("scope", "name", "pk")

    def get_queryset(self):
        return TaskDefinition.objects.launchable_by(self.request.user).select_related("department", "current_revision")

    @extend_schema(
        description="チャットからタスクを起動する。起動した人の権限で動き、固定したSkill・Connectorを起動した人がすべて"
        "使えなければ断る。入力は手動実行と同じく、タスクの定義で決めた項目だけを受け付ける（会話の文脈は渡さない）。"
        "起動した会話に、Runを指すカードのメッセージを足す",
        request={"application/json": TaskRunCreateSerializer, "multipart/form-data": TASK_RUN_MULTIPART},
        parameters=[
            OpenApiParameter("conversation", str, required=True, description="起動した会話のID（カードを足す）"),
            OpenApiParameter(
                "client_request_id",
                str,
                required=True,
                description="画面が起動ごとに作るID（64文字まで）。同じ会話で同じIDの再送には、前に起動したRunを"
                "返す（応答が失われた後の再送で、二重に起動しない）",
            ),
            OpenApiParameter(
                "version",
                int,
                description="画面で確かめた版（任意）。今の版と違えば409にし、確かめていない入力の項目では起動しない",
            ),
        ],
        responses={201: TaskRunSerializer, 200: TaskRunSerializer, 409: CONFLICT},
    )
    @action(detail=True, methods=["post"], serializer_class=TaskRunCreateSerializer)
    def run(self, request, *args, **kwargs):
        # 修正チャットからは起動しない（修正チャットはそのタスクだけを動かす。design.md §11.11）
        conversation = get_object_or_404(
            Conversation.objects.owned_by(request.user).filter(purpose=ConversationPurpose.CHAT),
            uid=request.query_params.get("conversation", ""),
        )
        client_request_id = request.query_params.get("client_request_id", "")
        if not client_request_id or len(client_request_id) > 64:
            raise ValidationError({"client_request_id": [_("起動のID（64文字まで）を指定してください")]})
        # 同じ要求の再送には、前に起動したRunを返す（版や入力、今も起動できるかを確かめ直さない。起動の後に印を
        # 外されても、起動済みのRunは残るため）
        try:
            run = launched_run(conversation, client_request_id, kwargs["uid"])
        except LaunchIdConflict as exc:
            raise Conflict(str(exc)) from exc
        if run is not None:
            return self._launched(request, run, status.HTTP_200_OK)
        task = self.get_object()
        version = request.query_params.get("version")
        if version is not None and not version.isdigit():
            raise ValidationError({"version": [_("版の番号を指定してください")]})
        if version is not None and int(version) != task.version_number:
            raise Conflict(VERSION_CHANGED)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            run = start_task_run(
                task,
                inputs=serializer.validated_data["inputs"],
                actor=request.user,
                launch=RunLaunch.CHAT,
                expected_version=int(version) if version is not None else None,
                conversation=conversation,
                client_request_id=client_request_id,
            )
        except IntegrityError:
            # 同じ要求が同時に届き、先に受け付けた方がある。別の要求とIDが重なったときは409
            try:
                run = launched_run(conversation, client_request_id, task.uid)
            except LaunchIdConflict as exc:
                raise Conflict(str(exc)) from exc
            if run is None:
                raise
            return self._launched(request, run, status.HTTP_200_OK)
        except VersionConflict as exc:
            raise Conflict(VERSION_CHANGED) from exc
        except InvalidInputs as exc:
            raise ValidationError({"inputs": exc.errors}) from exc
        except CannotRun as exc:
            raise ValidationError({"non_field_errors": [str(exc)]}) from exc
        return self._launched(request, run, status.HTTP_201_CREATED)

    def _launched(self, request, run: Run, code: int) -> Response:
        run = Run.objects.with_logs_visible(request.user).get(pk=run.pk)
        return Response(TaskRunSerializer(run, context=self.get_serializer_context()).data, status=code)


class TaskMixin:
    """URLのtaskを、利用者が管理できるタスクに限定して取得する"""

    kwargs: dict[str, str]

    @property
    def task(self) -> TaskDefinition:
        if not hasattr(self, "_task"):
            user = self.request.user  # type: ignore[attr-defined]
            self._task = get_object_or_404(TaskDefinition.objects.manageable_by(user), uid=self.kwargs["task"])
        return self._task


@extend_schema(description="タスクの版の履歴", tags=["app/task/revision"])
class AppTaskRevisionViewSet(TaskMixin, ReadOnlyModelViewSet):
    permission_classes = [AppUser]
    lookup_field = "number"
    queryset = TaskDefinitionRevision.objects.select_related("model_profile", "created_by")
    serializer_class = TaskDefinitionRevisionSerializer
    ordering = ("-number",)

    def get_queryset(self):
        queryset = super().get_queryset().filter(task=self.task)
        if self.action == "retrieve":
            queryset = queryset.select_related(
                "created_by",
                "model_profile__current_version__connection",
                "destination__current_revision",
                "destination__department",
                "interaction_destination__current_revision",
                "interaction_destination__department",
            )
        return queryset

    @extend_schema(
        description="タスクの版の中身と、ほかの版からの変更（design.md §11.9）",
        parameters=[
            OpenApiParameter("base", OpenApiTypes.INT, description="比べる版の番号（省略時は1つ前の版）"),
        ],
        responses=TaskDefinitionRevisionDetailSerializer,
    )
    def retrieve(self, request, *args, **kwargs):
        revision = self.get_object()
        value = request.query_params.get("base")
        if value is None:
            base = self.get_queryset().filter(number=revision.number - 1).first()
        elif value.isdecimal() and len(value) < 10:
            base = get_object_or_404(self.get_queryset(), number=int(value))
        else:
            raise ValidationError({"base": _("版の番号を送ってください")})
        context = {**self.get_serializer_context(), "base": base}
        return Response(TaskDefinitionRevisionDetailSerializer(revision, context=context).data)


@extend_schema(
    description="タスクのRunの履歴（結果とログを見られるもの。authorization.md §7.1）。1つのRunは、チャットから起動した"
    "人も結果だけを読める（`can_view_logs` が偽。作業の計画・使ったSkill・配信は空にする）",
    tags=["app/task/run"],
)
@extend_schema_view(
    destroy=extend_schema(
        description="タスクの実行を論理削除する（その実行のログを見られる人。design.md §8）。動いていれば停止を依頼し、"
        "全部止まったらワークスペースを消す。履歴・入力・成果物は残すが、誰にも見せない。まだ送っていない配信と、出口へ"
        "渡した取得URLは使えなくなる。修正チャットの中の実行は、修正チャットの削除で消す",
    ),
)
class AppTaskRunViewSet(TaskMixin, mixins.DestroyModelMixin, ReadOnlyModelViewSet):
    """一覧はタスクを今管理できる人（タスクの画面の実行の履歴）。1つのRunは、Runの結果を見られる人（実行した
    ときの範囲と部門で判定する。チャットから起動した人を含む。authorization.md §7.1）なら、タスクを移した・消した後も
    読める。消せるのは、ログを見られる人だけ"""

    permission_classes = [AppUser]
    lookup_field = "uid"
    queryset = Run.objects.select_related(
        "task",
        "budget",
        "conversation",
        "model_version__profile",
        "task_revision__destination",
        "interaction_revision__destination",
        "external_thread",
        "owner",
        "trigger_receipt__binding",
        "trigger_receipt__binding_revision",
    ).prefetch_related(
        prefetch_todos(),
        Prefetch(
            "deliveries",
            queryset=Delivery.objects.select_related("destination_revision__destination").order_by("created", "pk"),
        ),
    )
    serializer_class = TaskRunSerializer
    filterset_fields = ["status", "launch"]
    ordering = ("-created", "-pk")

    def get_queryset(self):
        user = self.request.user
        if self.action == "list":
            # 修正チャットのRunは修正チャットの持ち物で、本番の実行の一覧には出さない（design.md §11.11）
            runs = Run.objects.visible_to(user).exclude(launch=RunLaunch.FIX)
            qs = cast(RunQuerySet, super().get_queryset())
            return qs.filter(pk__in=runs.values("pk"), task=self.task).with_cost()
        qs = cast(RunQuerySet, super().get_queryset())
        return (
            qs.filter(pk__in=Run.objects.results_visible_to(user).values("pk"), task__uid=self.kwargs["task"])
            .with_logs_visible(user)
            .with_cost()
        )

    def perform_destroy(self, instance: Run) -> None:
        if not logs_visible(instance):
            raise PermissionDenied(_("この実行を削除できるのは、実行のログを見られる人だけです"))
        if instance.launch == RunLaunch.FIX:
            raise ValidationError({"non_field_errors": [_("修正チャットの中の実行は、修正チャットを削除して消します")]})
        instance.conversation.close(delete=True, actor=self.request.user)

    @extend_schema(
        description="Runの停止を依頼する（Runの結果を見られる人。チャットから起動した人も、自分が起動したRunを止められる）",
        request=RunCancelSerializer,
        responses={200: TaskRunSerializer, 409: OpenApiResponse(description="他の処理と競合した")},
    )
    @action(detail=True, methods=["post"], serializer_class=RunCancelSerializer)
    def cancel(self, request, *args, **kwargs):
        run = self.get_object()
        serializer = self.get_serializer(instance=run, data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save(actor=request.user)
        return Response(TaskRunSerializer(self.get_object(), context=self.get_serializer_context()).data)


class TaskRunHistoryFilter(filters.FilterSet):
    status = filters.ChoiceFilter(label=_("状態"), choices=RunStatus.choices)
    launch = filters.ChoiceFilter(label=_("起動のしかた"), choices=RunLaunch.choices)
    task_name = filters.CharFilter(
        label=_("タスクの名前（受付時のもの）"), field_name="manifest__fixed__task__name", lookup_expr="icontains"
    )

    class Meta:
        model = Run
        fields = ["status", "launch", "task_name"]


@extend_schema(
    description="タスクをまたいだ実行の履歴（design.md §11.9）。本番の実行（入口・手動実行・チャットからの起動）の"
    "うち、Runの結果を見られるもの（実行したときの範囲と部門で判定する。チャットから起動した人には自分が起動したRunの"
    "結果だけ。authorization.md §7.1）。修正チャットのRunは出さない",
    tags=["app/task/run"],
)
class AppTaskRunHistoryViewSet(mixins.ListModelMixin, GenericViewSet):
    permission_classes = [AppUser]
    queryset = AppTaskRunViewSet.queryset
    serializer_class = TaskRunSerializer
    filterset_class = TaskRunHistoryFilter
    ordering = ("-created", "-pk")

    def get_queryset(self):
        user = self.request.user
        runs = Run.objects.results_visible_to(user).filter(trigger=RunTrigger.TASK).exclude(launch=RunLaunch.FIX)
        qs = cast(RunQuerySet, super().get_queryset())
        return qs.filter(pk__in=runs.values("pk")).with_logs_visible(user).with_cost()


@extend_schema(
    description="タスクのRunの会話のメッセージ（最初の依頼とエージェントの応答。タスクのRunの会話は会話のAPIに出さない）。"
    "チャットから起動した人には、エージェントの応答だけを返す（最初の依頼はタスクの定義から作るので見せない）",
    tags=["app/task/run"],
)
class AppTaskRunMessageViewSet(mixins.ListModelMixin, GenericViewSet):
    permission_classes = [AppUser]
    queryset = ConversationMessage.objects.select_related("run", "sender", "instruction").prefetch_related(
        Prefetch("attachments", queryset=Artifact.objects.select_related("blob", "run").order_by("pk")),
    )
    serializer_class = MessageSerializer
    ordering = "-pk"

    @cached_property
    def run(self) -> Run:
        """URLのRun（Runの結果を見られる人だけ。タスクを移した・消した後も読める）"""
        user = self.request.user
        runs = (
            Run.objects.results_visible_to(user)
            .filter(task__uid=self.kwargs["task"])
            .select_related("conversation")
            .with_logs_visible(user)
        )
        return get_object_or_404(runs, uid=self.kwargs["run"])

    @property
    def conversation(self):
        return self.run.conversation

    def get_queryset(self):
        # 修正チャットの会話には、ほかのRunのメッセージもあるので、このRunのものだけにする
        qs = super().get_queryset().filter(conversation=self.conversation, run=self.run)
        return qs if logs_visible(self.run) else qs.filter(role=MessageRole.AGENT)


@extend_schema(
    description="タスクの入口（Webhook）の一覧・作成・変更・停止・鍵の作り直し（タスクを管理できる人。"
    "authorization.md §5.5）。1つのタスクに複数の入口を付けられる",
    tags=["app/task/trigger"],
)
@extend_schema_view(
    create=extend_schema(responses={201: TriggerBindingKeySerializer}),
    update=extend_schema(
        request=TriggerBindingUpdateSerializer, responses={200: TriggerBindingSerializer, 409: CONFLICT}
    ),
    partial_update=extend_schema(
        request=TriggerBindingUpdateSerializer, responses={200: TriggerBindingSerializer, 409: CONFLICT}
    ),
    destroy=extend_schema(description="入口を消す。鍵はすぐに使えなくなる（受け付けたRunは止めない）"),
)
class AppTaskTriggerViewSet(TaskMixin, SoftDeleteMixin, ModelViewSet):
    permission_classes = [AppUser]
    lookup_field = "uid"
    # 鍵を作った人の権限の判定を行で使い回すので、同じ人を同じオブジェクトにする（select_relatedにしない）
    queryset = (
        TriggerBinding.objects.alive()
        .select_related("task__department", "task__current_revision", "current_revision", "created_by")
        .prefetch_related("key_created_by")
    )
    serializer_class = TriggerBindingSerializer
    ordering = ("name", "pk")

    def get_queryset(self):
        return super().get_queryset().filter(task=self.task)

    def get_serializer_class(self):
        if self.action in ("update", "partial_update"):
            return TriggerBindingUpdateSerializer
        return super().get_serializer_class()

    def create(self, request, *args, **kwargs):
        context = {**self.get_serializer_context(), "task": self.task}
        serializer = self.get_serializer(data=request.data, context=context)
        serializer.is_valid(raise_exception=True)
        binding = serializer.save(actor=request.user)
        data = TriggerBindingKeySerializer(binding, context=self.get_serializer_context()).data
        return Response(data, status=status.HTTP_201_CREATED)

    def perform_update(self, serializer):
        serializer.save(actor=self.request.user)

    @extend_schema(description="停止する。新しい要求を受け付けない", request=None, responses=TriggerBindingSerializer)
    @action(detail=True, methods=["post"], serializer_class=TriggerBindingStateSerializer)
    def suspend(self, request, *args, **kwargs):
        return self._change_state(request, TriggerBindingSerializer, suspended=True)

    @extend_schema(description="停止を解く", request=None, responses=TriggerBindingSerializer)
    @action(detail=True, methods=["post"], serializer_class=TriggerBindingStateSerializer)
    def resume(self, request, *args, **kwargs):
        return self._change_state(request, TriggerBindingSerializer, suspended=False)

    @extend_schema(
        description="鍵（署名の入口では秘密）を作り直す。前の鍵・秘密はすぐに使えなくなる。新しい鍵・Yorikiが作った"
        "秘密は応答で一度だけ返す。署名の入口では、送り元が作った秘密を送れる",
        request=TriggerBindingStateSerializer,
        responses=TriggerBindingKeySerializer,
    )
    @action(detail=True, methods=["post"], url_path="rotate_key", serializer_class=TriggerBindingStateSerializer)
    def rotate_key(self, request, *args, **kwargs):
        if self.get_object().is_schedule:
            raise ValidationError(_("スケジュールの入口は鍵を持ちません"))
        return self._change_state(
            request, TriggerBindingKeySerializer, data=request.data, rotate_key=True, actor=request.user
        )

    @transaction.atomic
    def _change_state(self, request, output, data=None, **changes) -> Response:
        serializer = self.get_serializer(instance=self.get_object(), data=data or {})
        serializer.is_valid(raise_exception=True)
        binding = serializer.save(**changes)
        return Response(output(binding, context=self.get_serializer_context()).data)

    @extend_schema(
        description="サンプルのpayload（JSON）で、重複のキーと項目の取り出しを試す（保存しない。design.md §4.2）。"
        "保存していない受け取り方でも試せる",
        request=TriggerPreviewSerializer,
        responses=TriggerPreviewSerializer,
    )
    @action(detail=True, methods=["post"], serializer_class=TriggerPreviewSerializer)
    def preview(self, request, *args, **kwargs):
        binding = self.get_object()
        if binding.is_schedule:
            raise ValidationError(_("サンプルのpayloadで試せるのはWebhookの入口だけです"))
        serializer = TriggerPreviewSerializer(data=request.data, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        return Response(serializer.preview(binding))

    @extend_schema(
        description="cron式から、これから動く時刻を出す（保存しない。スケジュールの入口の画面で使う）",
        request=SchedulePreviewSerializer,
        responses=SchedulePreviewSerializer,
    )
    @action(detail=False, methods=["post"], url_path="schedule_preview", serializer_class=SchedulePreviewSerializer)
    def schedule_preview(self, request, *args, **kwargs):
        self.task  # noqa: B018  管理できるタスクかを確かめる
        serializer = SchedulePreviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(SchedulePreviewSerializer(serializer.preview()).data)


class TaskTriggerMixin(TaskMixin):
    """URLの入口を、管理できるタスクの入口に限定して取得する"""

    @property
    def binding(self) -> TriggerBinding:
        if not hasattr(self, "_binding"):
            self._binding = get_object_or_404(
                TriggerBinding.objects.alive(), task=self.task, uid=self.kwargs["binding"]
            )
        return self._binding


@extend_schema(description="入口の受け取り方の版の履歴", tags=["app/task/trigger/revision"])
class AppTaskTriggerRevisionViewSet(TaskTriggerMixin, ReadOnlyModelViewSet):
    permission_classes = [AppUser]
    lookup_field = "number"
    queryset = TriggerBindingRevision.objects.select_related("created_by")
    serializer_class = TriggerBindingRevisionSerializer
    ordering = ("-number",)

    def get_queryset(self):
        return super().get_queryset().filter(binding=self.binding)


@extend_schema(description="入口の受付の履歴（Runの状態まで）", tags=["app/task/trigger/receipt"])
class AppTaskTriggerReceiptViewSet(TaskTriggerMixin, mixins.ListModelMixin, GenericViewSet):
    permission_classes = [AppUser]
    queryset = TriggerReceipt.objects.select_related("binding_revision", "run__conversation")
    serializer_class = TriggerReceiptSerializer
    ordering = ("-created", "-pk")

    def get_queryset(self):
        return super().get_queryset().filter(binding=self.binding)


class TriggerBindingFilter(filters.FilterSet):
    key_needs_rotation = filters.BooleanFilter(
        label=_("鍵・秘密の確認が要る"),
        method="filter_key_needs_rotation",
        help_text=_("真なら、鍵・署名の秘密を作った人がタスクを管理できない入口（警告のあるもの）だけ"),
    )

    class Meta:
        model = TriggerBinding
        fields = ["suspended", "key_needs_rotation"]

    def filter_key_needs_rotation(self, queryset, name, value):
        if value is None:
            return queryset
        # 判定は今の権限で行う（表示と同じ key_needs_rotation）。入口の数は多くないので、1件ずつ判定する
        ids = [binding.pk for binding in queryset if binding.key_needs_rotation == value]
        return queryset.filter(pk__in=ids)


@extend_schema(
    description="発行済みの入口の一覧（見るだけ。所属を問わない。authorization.md §5.5）。入口を作る・変えるのは、"
    "タスクを管理できる人がタスクの画面で行う",
    tags=["manage/trigger_binding"],
)
class TriggerBindingViewSet(mixins.ListModelMixin, GenericViewSet):
    # view だけで判定する（`ModelPermissions` は change でも見せる。この一覧では change は何も任せない）
    permission_classes = [require_permission("task.view_triggerbinding")]
    # 鍵を作った人の権限の判定を行で使い回すので、同じ人を同じオブジェクトにする（select_relatedにしない）
    queryset = (
        TriggerBinding.objects.alive()
        .select_related("task__department", "created_by")
        .prefetch_related("key_created_by")
    )
    serializer_class = TriggerBindingListSerializer
    filterset_class = TriggerBindingFilter

    def get_queryset(self):
        # 個人のタスク（のスケジュール）は出さない。個人のタスクは本人だけが見る（authorization.md §5.5）
        return super().get_queryset().exclude(task__scope=TaskScope.PERSONAL)

    search_fields = ("name", "task__name")
    ordering = ("name", "pk")


def hook_error(
    code: str, detail: "str | StrPromise", http_status: int, errors: dict[str, str] | None = None
) -> Response:
    body: dict[str, object] = {"code": code, "detail": str(detail)}
    if errors:
        body["inputs"] = errors
    return Response(body, status=http_status)


HOOK_ERRORS = {
    400: OpenApiResponse(HookErrorSerializer, description="payloadの形・項目の誤り（Runは作らない）"),
    401: OpenApiResponse(description="鍵・署名がないか、正しくない"),
    403: OpenApiResponse(HookErrorSerializer, description="入口が停止中"),
    409: OpenApiResponse(
        HookErrorSerializer, description="同じイベントIDで違う内容を受け取った、またはタスクを今は実行できない"
    ),
    413: OpenApiResponse(HookErrorSerializer, description="payloadが入口の上限より大きい"),
    429: OpenApiResponse(
        HookErrorSerializer,
        description="入口ごと・タスク単位の受付頻度の上限に達している"
        "（design.md §4.2・§9.3。しばらくしてから送り直す）",
    ),
    415: OpenApiResponse(HookErrorSerializer, description="受け付けない形式"),
}


@extend_schema(
    description="Webhookでタスクを起動する（design.md §4.2）。受け付けたら202とrun_idを返し、作業の完了を待たない。"
    "同じイベントID（入口で指定した場所・Idempotency-Key ヘッダー・推奨の形式の event_id）の再送には、前のRunを"
    "200で返す。ファイルは multipart/form-data で付ける（URLの取得はしない）",
    tags=["hooks/task"],
    request={
        "application/json": OpenApiTypes.OBJECT,
        "application/x-www-form-urlencoded": OpenApiTypes.OBJECT,
        "multipart/form-data": OpenApiTypes.OBJECT,
        "text/plain": OpenApiTypes.STR,
    },
    parameters=[OpenApiParameter("Idempotency-Key", str, OpenApiParameter.HEADER, required=False)],
    responses={202: HookReceivedSerializer, 200: HookReceivedSerializer, **HOOK_ERRORS},
)
class HookTaskViewSet(GenericViewSet):
    authentication_classes = [WebhookAuthentication]
    permission_classes = [WebhookTaskPermission]
    serializer_class = HookReceivedSerializer

    def create(self, request, *args, **kwargs):
        binding: TriggerBinding = request.auth
        revision = binding.current_revision
        if not binding.in_service() or revision is None:
            return hook_error("trigger_suspended", _("この入口は停止中です"), status.HTTP_403_FORBIDDEN)
        limit = revision.max_payload_bytes
        body = read_body(request, limit)
        if body is None:
            return hook_error(
                "payload_too_large",
                _("payloadが大きすぎます（上限 %(limit)s バイト）") % {"limit": limit},
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        try:
            run, created = receive_webhook(
                binding,
                body=body,
                content_type=request.META.get("CONTENT_TYPE", ""),
                idempotency_key=self._idempotency_key(request, binding),
            )
        except PayloadError as exc:
            return hook_error(exc.code, exc.detail, exc.status, exc.errors)
        except InvalidInputs as exc:
            return hook_error("invalid_inputs", str(exc), status.HTTP_400_BAD_REQUEST, exc.errors)
        except CannotRun as exc:
            # 理由にはタスクの中身（Skill・Connectorの名前、上限の値等）が入るので、送り元には返さずログに残す
            logger.warning("webhook %s cannot start task %s: %s", binding.uid, binding.task.uid, exc)
            return self._cannot_run(exc)
        if run is None or run.conversation.deleted:
            # 前に受け付けた要求の実行を削除した。状態を確かめる口と同じく、消した実行の中身は返さない（design.md §8）
            data = {"run_id": None, "status": "deleted", "failure_code": None, "duplicate": True}
        else:
            data = {**HookRunSerializer(run).data, "duplicate": not created}
        return Response(data, status=status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK)

    @staticmethod
    def _cannot_run(exc: CannotRun) -> Response:
        # タスク単位の上限（design.md §9.3）は、送り元が時間をおいて送り直せるように分けて知らせる
        if isinstance(exc, RunLimitReached):
            return hook_error(
                "task_run_limit",
                _("このタスクの受付の上限に達しています。しばらくしてから送り直してください"),
                status.HTTP_429_TOO_MANY_REQUESTS,
            )
        return hook_error("task_unavailable", _("タスクを今は実行できません"), status.HTTP_409_CONFLICT)

    @staticmethod
    def _idempotency_key(request, binding: TriggerBinding) -> str | None:
        """`Idempotency-Key` ヘッダー。Standard Webhooksの署名の入口では、なければ `webhook-id`（design.md §4.2）"""
        key = request.headers.get("Idempotency-Key")
        if key is None and binding.auth == TriggerAuth.STANDARD_WEBHOOKS:
            key = request.headers.get("webhook-id")
        return key


@extend_schema(
    description="Webhookで起動したRunの状態（authorization.md §7.1）。状態と決まった失敗のコードだけを返す",
    tags=["hooks/task/run"],
)
class HookTaskRunViewSet(mixins.RetrieveModelMixin, GenericViewSet):
    authentication_classes = [WebhookKeyAuthentication]
    permission_classes = [WebhookTaskPermission]
    lookup_field = "uid"
    lookup_url_kwarg = "run_id"
    queryset = Run.objects.all()
    serializer_class = HookRunSerializer

    def get_queryset(self):
        # この入口が受け付けたRunだけ。消した実行は、ないものとして扱う（design.md §8）
        return super().get_queryset().filter(trigger_receipt__binding=self.request.auth, conversation__deleted=False)
