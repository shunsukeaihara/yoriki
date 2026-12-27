import copy
import json
from decimal import Decimal
from typing import Any

import jsonschema
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.db import models, transaction
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.fields import empty
from rest_framework.utils import html

from connector.models import Connector
from delivery.models import Delivery, DeliveryStatus, Destination, NotifyContent, NotifyEvent
from delivery.serializers import DestinationChoiceSerializer
from harness.result_files import file_format_problem
from harness.tools.base import schema_problem
from llm.models import ModelProfile
from llm.serializers import AppModelProfileSerializer
from plugin import builtin, registry
from plugin.spec import ExtensionType
from run.models import Run, RunEndReason, RunKind, RunLaunch, RunStatus
from run.serializers import RunSerializer
from skill.models import Skill
from usage import budget as budgets
from usage.models import BudgetSettings
from user.models import Department
from user.serializers import MinimumDepartmentSerializer, MinimumUserSerializer
from utils.exceptions import Conflict
from utils.fields import NormalizedTextField
from utils.serializers import ReadOnlyModelSerializer

from . import checks
from .cron import CronError
from .cron import parse as parse_cron
from .dispatch import plan_run, receipt_limit_reached, received_run, rerun_problem
from .errors import CannotRun, VersionConflict
from .inputs import InputFile, clean_inputs, render
from .models import (
    DEFAULT_MAX_PAYLOAD_BYTES,
    MAX_PAYLOAD_BYTES,
    REVISION_FIELDS,
    SCHEDULE_TRIGGER,
    SIGNATURE_AUTHS,
    TRIGGER_REVISION_FIELDS,
    WEBHOOK_TASK_SCOPES,
    SignatureEncoding,
    TaskAction,
    TaskDefinition,
    TaskDefinitionRevision,
    TaskInputType,
    TaskScope,
    TriggerAuth,
    TriggerBinding,
    TriggerBindingRevision,
    TriggerReceipt,
)
from .revisions import RevisionNames, revision_changes, revision_contents
from .signature import check_secret
from .webhook import PayloadError, dedup_key, input_values, parse_path, parse_payload

MAX_PROMPT_TEMPLATE = 20_000
MAX_CHOICES = 100
MAX_NOTIFICATION_INSTRUCTIONS = 4000


class TaskSkillSerializer(serializers.Serializer):
    skill = serializers.CharField(max_length=30, help_text=_("SkillのID"))
    version = serializers.IntegerField(
        min_value=1, help_text=_("固定する版の番号。Skillが新しい版を公開しても変わらない")
    )


class TaskInputSerializer(serializers.Serializer):
    name = serializers.RegexField(
        checks.INPUT_NAME_RE, help_text=_("項目の名前（英小文字・数字・_）。テンプレートでは {{ inputs.名前 }}")
    )
    label = serializers.CharField(max_length=100, help_text=_("画面に出す名前"))  # type: ignore[assignment]
    type = serializers.ChoiceField(choices=TaskInputType.choices)
    required = serializers.BooleanField(default=False)  # type: ignore[assignment]
    description = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    choices = serializers.ListField(
        child=serializers.CharField(max_length=200),
        required=False,
        default=list,
        max_length=MAX_CHOICES,
        help_text=_("型が選択肢のときの選べる値"),
    )
    max_length = serializers.IntegerField(
        min_value=1, max_value=10_000, required=False, allow_null=True, default=None, help_text=_("文字の長さの上限")
    )

    def validate(self, attrs):
        # 手動実行のmultipartでは、ファイル以外の値を `inputs` のフィールドで送るので、ファイルの項目の名前に使わせない
        if attrs["type"] == TaskInputType.FILE and attrs["name"] == "inputs":
            raise serializers.ValidationError({"name": _("inputs は型がファイルの項目の名前に使えません")})
        if attrs["type"] == TaskInputType.CHOICE:
            if not attrs["choices"]:
                raise serializers.ValidationError({"choices": _("選択肢を入力してください")})
            attrs["choices"] = list(dict.fromkeys(attrs["choices"]))
        else:
            attrs["choices"] = []
        if attrs["type"] != TaskInputType.STRING:
            attrs["max_length"] = None
        return attrs


KEY_NEEDS_ROTATION_HELP = _(
    "鍵・署名の秘密を作った人がタスクを管理できない（手元に残っているおそれがあるので、作り直しを確かめる）。"
    "作り直すと消える"
)


class TaskTriggerSerializer(ReadOnlyModelSerializer):
    """タスクの一覧・詳細に出す入口の要約（設定は入口のAPI `app/v1/tasks/{task}/triggers/`）"""

    id = serializers.CharField(source="uid", read_only=True)
    extension = serializers.CharField(read_only=True)
    extension_name = serializers.CharField(read_only=True)
    key_needs_rotation = serializers.BooleanField(read_only=True, help_text=KEY_NEEDS_ROTATION_HELP)

    class Meta:
        model = TriggerBinding
        fields = [
            "id",
            "extension",
            "extension_name",
            "name",
            "suspended",
            "key_prefix",
            "key_needs_rotation",
            "next_fire_at",
            "created",
        ]


# 入口の種類（OpenAPIの TriggerExtensionEnum）
TRIGGER_EXTENSION_CHOICES = [(builtin.WEBHOOK_TRIGGER, "Webhook"), (SCHEDULE_TRIGGER, _("スケジュール"))]

# 版の項目（OpenAPIの TaskRevisionFieldEnum）
REVISION_FIELD_CHOICES = [(name, name) for name in REVISION_FIELDS]

# タスク単位の上限（版の外。design.md §9.3）
RUN_LIMIT_FIELDS = ("hourly_runs_limit", "concurrent_runs_limit", "run_cost_limit")
MAX_RUNS_LIMIT = 100_000


class TaskDefinitionSerializer(serializers.ModelSerializer):
    """タスクの作成と表示（定義を管理できる人だけが見る。authorization.md §5.3）。中身は今の版の値を平らに出す。

    中身を変えて保存すると、サーバーが新しい版を作る。更新では、編集を始めた時点の `version` を送り、その間に他の人が
    版を作っていたら409になる。範囲と部門は作成時に決め、更新では変えない
    """

    id = serializers.CharField(source="uid", read_only=True)
    scope = serializers.ChoiceField(choices=TaskScope.choices, help_text=_("範囲。作成した後は変えられない"))
    scope_display = serializers.CharField(source="get_scope_display", read_only=True)
    department: "serializers.SlugRelatedField[Department]" = serializers.SlugRelatedField(
        slug_field="uid",
        queryset=Department.objects.active(),
        required=False,
        allow_null=True,
        help_text=_("部門の範囲では必須。作成した後は変えられない"),
    )
    department_info = MinimumDepartmentSerializer(source="department", read_only=True, allow_null=True)
    owner = MinimumUserSerializer(read_only=True, allow_null=True)
    name = serializers.CharField(max_length=100)
    version = serializers.IntegerField(
        source="version_number",
        min_value=0,
        required=False,
        help_text=_("今の版。更新では、編集を始めた時点の値を送る（作成では送らない）"),
    )
    description = NormalizedTextField(
        source="current_revision.description", max_length=2000, required=False, allow_blank=True, default=""
    )
    prompt_template = NormalizedTextField(
        source="current_revision.prompt_template",
        max_length=MAX_PROMPT_TEMPLATE,
        help_text=_("Runの最初の依頼文。{{ inputs.名前 }} に入力の値を文字として埋め込む"),
    )
    skills = TaskSkillSerializer(source="current_revision.skills", many=True, required=False, default=list)
    connectors = serializers.ListField(
        source="current_revision.connectors",
        child=serializers.CharField(max_length=30),
        required=False,
        default=list,
        max_length=checks.MAX_TASK_CONNECTORS,
        help_text=_("使うConnectorのID。タスクのRunでは、エージェントはここにあるものだけを使う"),
    )
    model_profile: "serializers.SlugRelatedField[ModelProfile]" = serializers.SlugRelatedField(
        source="current_revision.model_profile",
        slug_field="uid",
        queryset=ModelProfile.objects.filter(deleted=False).select_related("current_version"),
    )
    model_profile_info = AppModelProfileSerializer(source="current_revision.model_profile", read_only=True)
    effort = serializers.CharField(
        source="current_revision.effort",
        max_length=50,
        required=False,
        allow_blank=True,
        default="",
        help_text=_("空ならモデルの既定"),
    )
    handles_sensitive_data = serializers.BooleanField(
        source="current_revision.handles_sensitive_data",
        required=False,
        default=False,
        help_text=_("個人情報・機密情報を扱うタスク。機密のSkill・Connectorを使え、ローカルLLMのモデルだけを使う"),
    )
    inputs = TaskInputSerializer(source="current_revision.inputs", many=True, required=False, default=list)
    output_schema = serializers.JSONField(
        source="current_revision.output_schema",
        required=False,
        allow_null=True,
        default=None,
        help_text=_("業務結果のSchema。なければSkillのもの"),
    )
    destination: "serializers.SlugRelatedField[Destination]" = serializers.SlugRelatedField(
        source="current_revision.destination",
        slug_field="uid",
        queryset=Destination.objects.alive().select_related("current_revision", "department"),
        required=False,
        allow_null=True,
        default=None,
        help_text=_("結果の通知先（出口）。タスクの範囲で使ってよい出口だけ（候補は app/v1/destinations/）"),
    )
    destination_info = DestinationChoiceSerializer(
        source="current_revision.destination", read_only=True, allow_null=True
    )
    interaction_destination: "serializers.SlugRelatedField[Destination]" = serializers.SlugRelatedField(
        source="current_revision.interaction_destination",
        slug_field="uid",
        queryset=Destination.objects.alive().select_related("current_revision__connection", "department"),
        required=False,
        allow_null=True,
        default=None,
        help_text=_(
            "対話の出口（Slack等のチャネル。任意）。Runごとにスレッドを作って質問し、回答を受け、完了等を報告する。"
            "タスクの範囲で使ってよい対話の出口だけ（候補は app/v1/destinations/?channel=true）"
        ),
    )
    interaction_destination_info = DestinationChoiceSerializer(
        source="current_revision.interaction_destination", read_only=True, allow_null=True
    )
    notify_events = serializers.ListField(
        source="current_revision.notify_events",
        child=serializers.ChoiceField(choices=NotifyEvent.choices),
        required=False,
        default=list,
        max_length=len(NotifyEvent),
        help_text=_("通知するイベント。Webhookの入口があるタスクでは run.failed が必須"),
    )
    notify_content = serializers.ChoiceField(
        source="current_revision.notify_content",
        choices=NotifyContent.choices,
        required=False,
        default=NotifyContent.STATUS_AND_RESULT,
        help_text=_("通知の内容（状態だけ・業務結果・両方）"),
    )
    notification_instructions = NormalizedTextField(
        source="current_revision.notification_instructions",
        max_length=MAX_NOTIFICATION_INSTRUCTIONS,
        required=False,
        allow_blank=True,
        default="",
        help_text=_(
            "通知の書き方（任意）。業務のRunの最後に、これに従って完了の通知の文章と渡すファイルを決めさせる。"
            "通知先と完了（run.completed）の通知が要り、通知の内容に業務結果を含める。空なら決まった形で送る"
        ),
    )
    budget_department: "serializers.SlugRelatedField[Department]" = serializers.SlugRelatedField(
        slug_field="uid",
        queryset=Department.objects.active(),
        required=False,
        allow_null=True,
        help_text=_(
            "個人タスクの予算を計上する部門（持ち主が所属している部門から選ぶ。作成で省くと、所属が1つならその部門。"
            "空で所属がなければシステムの枠。版の外。design.md §9.1）"
        ),
    )
    budget_department_info = MinimumDepartmentSerializer(source="budget_department", read_only=True, allow_null=True)
    hourly_runs_limit = serializers.IntegerField(
        min_value=0,
        max_value=MAX_RUNS_LIMIT,
        required=False,
        allow_null=True,
        help_text=_(
            "1時間あたりの実行回数の上限（本番の実行。修正チャットの実行は数えない）。空なら基盤の既定に従い、"
            "0なら本番の実行を受け付けない。版の外。design.md §9.3"
        ),
    )
    concurrent_runs_limit = serializers.IntegerField(
        min_value=0,
        max_value=MAX_RUNS_LIMIT,
        required=False,
        allow_null=True,
        help_text=_(
            "同時実行数の上限（本番の実行）。空なら基盤の既定に従い、0なら本番の実行を受け付けない。版の外。"
            "design.md §9.3"
        ),
    )
    run_cost_limit = serializers.DecimalField(
        max_digits=14,
        decimal_places=2,
        min_value=Decimal("0.01"),
        required=False,
        allow_null=True,
        help_text=_(
            "1回の実行の利用額の上限（米ドル。修正チャットの実行にも効く）。計上先の予算の上限より下げるだけ。"
            "空なら計上先の予算の上限に従う。版の外。design.md §9.4"
        ),
    )
    change_reason = serializers.CharField(max_length=500, required=False, allow_blank=True, write_only=True)
    can_run = serializers.SerializerMethodField(help_text=_("今、手動で実行できるか（停止中でなく、版がある）"))
    triggers = serializers.SerializerMethodField(help_text=_("このタスクの入口"))
    created_by = MinimumUserSerializer(read_only=True)

    class Meta:
        model = TaskDefinition
        fields = [
            "id",
            "scope",
            "scope_display",
            "department",
            "department_info",
            "owner",
            "name",
            "suspended",
            "chat_launchable",
            "budget_department",
            "budget_department_info",
            "hourly_runs_limit",
            "concurrent_runs_limit",
            "run_cost_limit",
            "version",
            *REVISION_FIELDS,
            "model_profile_info",
            "destination_info",
            "interaction_destination_info",
            "change_reason",
            "can_run",
            "triggers",
            "created_by",
            "created",
            "updated",
        ]
        read_only_fields = ["suspended", "chat_launchable", "created", "updated"]

    def get_can_run(self, obj: TaskDefinition) -> bool:
        return obj.in_service()

    @extend_schema_field(TaskTriggerSerializer(many=True))
    def get_triggers(self, obj: TaskDefinition) -> list[dict[str, Any]]:
        if obj.pk is None:
            return []
        bindings = [b for b in obj.triggers.all() if not b.deleted]
        return list(TaskTriggerSerializer(bindings, many=True).data)

    def validate_skills(self, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(value) > checks.MAX_TASK_SKILLS:
            raise serializers.ValidationError(
                _("登録できるSkillは%(limit)s個までです") % {"limit": checks.MAX_TASK_SKILLS}
            )
        if len({e["skill"] for e in value}) != len(value):
            raise serializers.ValidationError(_("同じSkillを2回登録しています"))
        return [{"skill": e["skill"], "version": e["version"]} for e in value]

    def validate_connectors(self, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise serializers.ValidationError(_("同じConnectorを2回登録しています"))
        return value

    def validate_notify_events(self, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    def validate_inputs(self, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(value) > checks.MAX_INPUTS:
            raise serializers.ValidationError(_("入力の項目は%(limit)s個までです") % {"limit": checks.MAX_INPUTS})
        if len({i["name"] for i in value}) != len(value):
            raise serializers.ValidationError(_("同じ名前の項目があります"))
        return value

    def validate_output_schema(self, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise serializers.ValidationError(_("JSON Schemaのオブジェクトを入力してください"))
        try:
            jsonschema.Draft202012Validator.check_schema(value)
        except jsonschema.SchemaError as exc:
            raise serializers.ValidationError(
                _("JSON Schemaとして正しくありません：%(error)s") % {"error": exc.message}
            ) from exc
        # 業務結果のSchemaは submit_result の引数になるので、全プロバイダで通る範囲に限る（harness.md §7.3）
        if problem := schema_problem(value) or file_format_problem(value):
            raise serializers.ValidationError(
                _("業務結果のSchemaに使えない書き方があります：%(problem)s") % {"problem": problem}
            )
        return value

    def validate(self, attrs):
        user = self.context["request"].user
        if self.instance is None:
            scope = TaskScope(attrs["scope"])
            department = attrs.get("department") if scope == TaskScope.DEPARTMENT else None
            if scope == TaskScope.DEPARTMENT and department is None:
                raise serializers.ValidationError({"department": _("部門を選んでください")})
            # 作る人がその範囲で持つ権限。未保存のタスクで判定する（authorization.md §5.3）
            task = TaskDefinition(
                scope=scope, owner=user if scope == TaskScope.PERSONAL else None, department=department
            )
            if not task.can(user, TaskAction.MANAGE):
                raise PermissionDenied(_("この範囲にタスクを作る権限がありません"))
            attrs["department"] = department
        else:
            if "version_number" not in attrs:
                raise serializers.ValidationError({"version": _("編集を始めた時点の版を送ってください")})
            task = self.instance
            # 内容の検証より先に409にする（数で届いた版は、項目ごとの検証の前に to_internal_value() で照合している）
            if attrs["version_number"] != task.version_number:
                raise Conflict()
        if "name" in attrs:
            attrs["name"] = attrs["name"].strip()
            self._check_unique_name(task, attrs["name"])
        self._validate_budget_department(task, attrs, user)
        self._validate_run_cost_limit(task, attrs)
        content = self._content(attrs, task.current_revision if self.instance else None)
        if errors := checks.content_errors(task, content):
            raise serializers.ValidationError(errors)
        attrs["content"] = content
        return attrs

    def _validate_budget_department(self, task: TaskDefinition, attrs, user) -> None:
        """個人タスクだけが計上する部門を持つ。持ち主が所属している部門に限る"""
        if task.scope != TaskScope.PERSONAL:
            if attrs.get("budget_department") is not None:
                raise serializers.ValidationError(
                    {"budget_department": _("部門・全社・システムのタスクの予算は、タスクの範囲で決まります")}
                )
            attrs.pop("budget_department", None)
            return
        if "budget_department" not in attrs:
            if self.instance is None:
                attrs["budget_department"] = budgets.default_department(user)
            return
        department = attrs["budget_department"]
        if department is not None and not Department.objects.joined_by(task.owner).filter(pk=department.pk).exists():
            raise serializers.ValidationError({"budget_department": _("所属している部門を選んでください")})

    @staticmethod
    def _validate_run_cost_limit(task: TaskDefinition, attrs) -> None:
        """タスクの1回の上限は、計上先の予算の上限（部門の上書き、なければ既定）を超えられない"""
        value = attrs.get("run_cost_limit")
        if value is None:
            return
        target = copy.copy(task)
        if "budget_department" in attrs:
            target.budget_department = attrs["budget_department"]
        try:
            budget = budgets.for_task(target)
        except budgets.BudgetUnavailable:
            # 計上先が決まらない（実行も断られる）。決まった後は、実行のときに小さい方を使う
            return
        base = budget.run_cost_limit_value()
        if base is not None and value > base:
            raise serializers.ValidationError(
                {"run_cost_limit": _("計上先の予算の上限（%(limit)s米ドル）以下にしてください") % {"limit": base}}
            )

    def _check_unique_name(self, task: TaskDefinition, name: str) -> None:
        others = TaskDefinition.objects.filter(scope=task.scope, name=name, deleted=False)
        if task.scope == TaskScope.PERSONAL:
            others = others.filter(owner=task.owner)
        elif task.scope == TaskScope.DEPARTMENT:
            others = others.filter(department=task.department)
        if task.pk:
            others = others.exclude(pk=task.pk)
        if others.exists():
            raise serializers.ValidationError({"name": _("同じ範囲に同じ名前のタスクがあります")})

    @staticmethod
    def _content(attrs, current: TaskDefinitionRevision | None) -> dict[str, Any]:
        """送られた項目を優先し、残りは今の版の値で補う"""
        sent = attrs.pop("current_revision", {})
        return {name: sent[name] if name in sent else getattr(current, name) for name in REVISION_FIELDS}

    @transaction.atomic
    def create(self, validated_data) -> TaskDefinition:
        validated_data.pop("version_number", None)
        task = TaskDefinition.create_with_revision(
            scope=validated_data["scope"],
            name=validated_data["name"],
            department=validated_data["department"],
            actor=validated_data["actor"],
            change_reason=validated_data.get("change_reason", ""),
            content=validated_data["content"],
        )
        fields = []
        if validated_data.get("budget_department") is not None:
            task.budget_department = validated_data["budget_department"]
            fields.append("budget_department")
        for name in RUN_LIMIT_FIELDS:
            if validated_data.get(name) is not None:
                setattr(task, name, validated_data[name])
                fields.append(name)
        if fields:
            task.save(update_fields=[*fields, "updated"])
        return task

    @transaction.atomic
    def update(self, instance: TaskDefinition, validated_data) -> TaskDefinition:
        try:
            instance.revise(
                actor=validated_data["actor"],
                expected_version=validated_data["version_number"],
                change_reason=validated_data.get("change_reason", ""),
                **validated_data["content"],
            )
        except VersionConflict as exc:
            raise Conflict() from exc
        # 入口があるタスクは、失敗を知らせる先を外せない（design.md §4.2）。入口の作成もタスクの行を
        # ロックしてから確かめるので、行をロックした後（revise() の後）に確かめる
        if (
            not checks.notifies_failure(validated_data["content"])
            and TriggerBinding.objects.alive().filter(task=instance).exists()
        ):
            raise serializers.ValidationError(
                {
                    "notify_events": _(
                        "入口（Webhook・スケジュール）があるタスクでは、失敗（run.failed）を知らせる通知先か、"
                        "対話の出口が必要です"
                    )
                }
            )
        fields = ["current_revision", "updated"]
        if "name" in validated_data:
            instance.name = validated_data["name"]
            fields.append("name")
        if "budget_department" in validated_data:
            instance.budget_department = validated_data["budget_department"]
            fields.append("budget_department")
        for name in RUN_LIMIT_FIELDS:
            if name in validated_data:
                setattr(instance, name, validated_data[name])
                fields.append(name)
        # 変えた項目だけを保存する（行は revise() でロックしている）
        instance.save(update_fields=fields)
        return instance


class TaskReferenceSerializer(serializers.Serializer):
    """版に登録したSkill・Connectorの名前（削除されたものも、登録した名前のまま出す）"""

    id = serializers.CharField()
    name = serializers.CharField()
    deleted = serializers.BooleanField()


class TaskLimitDefaultsSerializer(serializers.Serializer):
    """タスクの上限を空にしたときに従う値（空なら無制限）"""

    hourly_runs = serializers.IntegerField(allow_null=True, help_text=_("1時間あたりの実行回数の上限の既定"))
    concurrent_runs = serializers.IntegerField(allow_null=True, help_text=_("同時実行数の上限の既定"))
    run_cost = serializers.DecimalField(
        max_digits=14,
        decimal_places=2,
        allow_null=True,
        help_text=_("計上先の予算の1回の実行の利用額の上限（米ドル）。タスクの値はこれ以下。計上先が決まらなければ空"),
    )


class TaskDefinitionDetailSerializer(TaskDefinitionSerializer):
    """タスクの詳細（編集画面）。一覧の項目に加えて、登録したSkill・Connectorの名前と、今の版が保存のときの検査に
    通らない理由（Skillの停止・Connectorの削除・範囲の外等。多くは実行も断られる）を返す"""

    skills_info = serializers.SerializerMethodField(help_text=_("登録したSkillの名前"))
    connectors_info = serializers.SerializerMethodField(help_text=_("登録したConnectorの名前"))
    problems = serializers.SerializerMethodField(
        help_text=_(
            "今の版が、保存のときの検査に通らない理由（なければ空）。版を作ったときより後の変更（Skillの停止・"
            "Connectorの削除等）で生じたもので、多くは実行も断られる"
        )
    )
    limit_defaults = serializers.SerializerMethodField(help_text=_("上限を空にしたときに従う値。design.md §9.3・§9.4"))

    class Meta(TaskDefinitionSerializer.Meta):
        fields = [*TaskDefinitionSerializer.Meta.fields, "skills_info", "connectors_info", "problems", "limit_defaults"]

    @extend_schema_field(TaskLimitDefaultsSerializer)
    def get_limit_defaults(self, obj: TaskDefinition) -> dict[str, Any]:
        defaults = BudgetSettings.load()
        try:
            run_cost = budgets.for_task(obj).run_cost_limit_value(defaults)
        except budgets.BudgetUnavailable:
            run_cost = None
        data = {
            "hourly_runs": defaults.task_hourly_runs,
            "concurrent_runs": defaults.task_concurrent_runs,
            "run_cost": run_cost,
        }
        return dict(TaskLimitDefaultsSerializer(data).data)

    @extend_schema_field(TaskReferenceSerializer(many=True))
    def get_skills_info(self, obj: TaskDefinition) -> list[dict[str, Any]]:
        revision = obj.current_revision
        if revision is None:
            return []
        uids = [entry["skill"] for _field, entry in checks.skill_entries(revision)]
        skills = {s.uid: s for s in Skill.objects.filter(uid__in=uids).only("uid", "name", "deleted")}
        return [{"id": s.uid, "name": s.name, "deleted": s.deleted} for uid in uids if (s := skills.get(uid))]

    @extend_schema_field(TaskReferenceSerializer(many=True))
    def get_connectors_info(self, obj: TaskDefinition) -> list[dict[str, Any]]:
        revision = obj.current_revision
        if revision is None:
            return []
        connectors = {
            c.uid: c for c in Connector.objects.filter(uid__in=revision.connectors).only("uid", "name", "deleted")
        }
        return [
            {"id": c.uid, "name": c.name, "deleted": c.deleted}
            for uid in revision.connectors
            if (c := connectors.get(uid))
        ]

    def get_problems(self, obj: TaskDefinition) -> list[str]:
        revision = obj.current_revision
        if revision is None:
            return []
        content = {name: getattr(revision, name) for name in REVISION_FIELDS}
        return [message for messages in checks.content_errors(obj, content).values() for message in messages]


class TaskDefinitionUpdateSerializer(TaskDefinitionDetailSerializer):
    """タスクの更新。範囲と部門は変えられないので、読み取り専用にする"""

    scope = serializers.ChoiceField(choices=TaskScope.choices, read_only=True)
    department = serializers.SlugRelatedField(slug_field="uid", read_only=True)
    name = serializers.CharField(max_length=100, required=False)
    prompt_template = NormalizedTextField(
        source="current_revision.prompt_template", max_length=MAX_PROMPT_TEMPLATE, required=False
    )
    model_profile = serializers.SlugRelatedField(
        source="current_revision.model_profile",
        slug_field="uid",
        queryset=ModelProfile.objects.filter(deleted=False).select_related("current_version"),
        required=False,
    )

    class Meta(TaskDefinitionDetailSerializer.Meta):
        pass

    def to_internal_value(self, data):
        # 別の人が版を作った後の保存は、項目ごとの検証（通知先・モデル設定等の参照）より先に409にする。今の版に対する
        # 誤りを古い画面に見せないため。保存の直前にも、行をロックしてから revise() が照合し直す
        version = data.get("version") if hasattr(data, "get") else None
        if self.instance is not None and isinstance(version, int) and version != self.instance.version_number:
            raise Conflict()
        return super().to_internal_value(data)

    def get_fields(self):
        # 部分更新でも、省いた項目に既定値を入れて今の版を上書きしないようにする
        fields = super().get_fields()
        for field in fields.values():
            if not field.read_only:
                field.required = False
                field.default = serializers.empty
        return fields


class TaskDefinitionRevisionSerializer(ReadOnlyModelSerializer):
    """版の表示（履歴）"""

    id = serializers.CharField(source="uid", read_only=True)
    skills = TaskSkillSerializer(many=True, read_only=True)
    inputs = TaskInputSerializer(many=True, read_only=True)
    model_profile: "serializers.SlugRelatedField[ModelProfile]" = serializers.SlugRelatedField(
        slug_field="uid", read_only=True
    )
    destination: "serializers.SlugRelatedField[Destination]" = serializers.SlugRelatedField(
        slug_field="uid", read_only=True, allow_null=True
    )
    interaction_destination: "serializers.SlugRelatedField[Destination]" = serializers.SlugRelatedField(
        slug_field="uid", read_only=True, allow_null=True
    )
    created_by = MinimumUserSerializer(read_only=True)

    class Meta:
        model = TaskDefinitionRevision
        fields = ["id", "number", *REVISION_FIELDS, "change_reason", "created_by", "created"]


class TaskRevisionContentSerializer(serializers.Serializer):
    field = serializers.ChoiceField(choices=REVISION_FIELD_CHOICES)
    is_text = serializers.BooleanField(help_text=_("長い文の項目か（そのまま改行して見せる）"))
    values = serializers.ListField(child=serializers.CharField(), help_text=_("画面に出す値。空なら未設定"))


class TaskRevisionChangeSerializer(serializers.Serializer):
    field = serializers.ChoiceField(choices=REVISION_FIELD_CHOICES)
    lines = serializers.ListField(
        child=serializers.CharField(allow_blank=True),
        help_text=_("長い文の項目の行ごとの差分（unified diff。`+`・`-`・`@@`）"),
    )
    before = serializers.ListField(child=serializers.CharField(), help_text=_("外れた値（長い文の項目では空）"))
    after = serializers.ListField(child=serializers.CharField(), help_text=_("加わった値（長い文の項目では空）"))


class TaskDefinitionRevisionDetailSerializer(TaskDefinitionRevisionSerializer):
    """版の中身と、`base` の版からの変更（design.md §11.9）。以前の版を編集欄に読み込むときの名前も返す"""

    skills_info = serializers.SerializerMethodField(help_text=_("登録したSkillの名前"))
    connectors_info = serializers.SerializerMethodField(help_text=_("登録したConnectorの名前"))
    model_profile_info = AppModelProfileSerializer(source="model_profile", read_only=True)
    destination_info = DestinationChoiceSerializer(source="destination", read_only=True, allow_null=True)
    interaction_destination_info = DestinationChoiceSerializer(
        source="interaction_destination", read_only=True, allow_null=True
    )
    base = serializers.SerializerMethodField(help_text=_("比べた版の番号。最初の版で、前の版がなければ空"))
    contents = serializers.SerializerMethodField(help_text=_("版の中身（画面に出す値）"))
    changes = serializers.SerializerMethodField(help_text=_("`base` の版から変わった項目"))

    class Meta(TaskDefinitionRevisionSerializer.Meta):
        fields = [
            *TaskDefinitionRevisionSerializer.Meta.fields,
            "skills_info",
            "connectors_info",
            "model_profile_info",
            "destination_info",
            "interaction_destination_info",
            "base",
            "contents",
            "changes",
        ]

    @cached_property
    def _names(self) -> RevisionNames:
        base = self.context.get("base")
        return RevisionNames([self.instance, *([base] if base else [])])  # type: ignore[list-item]

    @extend_schema_field(TaskReferenceSerializer(many=True))
    def get_skills_info(self, obj: TaskDefinitionRevision) -> list[dict[str, Any]]:
        uids = {entry["skill"] for entry in obj.skills}
        return [
            {"id": s.uid, "name": s.name, "deleted": s.deleted} for s in self._names.skills.values() if s.uid in uids
        ]

    @extend_schema_field(TaskReferenceSerializer(many=True))
    def get_connectors_info(self, obj: TaskDefinitionRevision) -> list[dict[str, Any]]:
        return [
            {"id": c.uid, "name": c.name, "deleted": c.deleted}
            for c in self._names.connectors.values()
            if c.uid in obj.connectors
        ]

    def get_base(self, obj: TaskDefinitionRevision) -> int | None:
        base = self.context.get("base")
        return base.number if base else None

    @extend_schema_field(TaskRevisionContentSerializer(many=True))
    def get_contents(self, obj: TaskDefinitionRevision) -> list[dict[str, Any]]:
        return revision_contents(obj, self._names)

    @extend_schema_field(TaskRevisionChangeSerializer(many=True))
    def get_changes(self, obj: TaskDefinitionRevision) -> list[dict[str, Any]]:
        base = self.context.get("base")
        return revision_changes(base, obj, self._names) if base else []


class TaskSuspendSerializer(serializers.Serializer):
    def update(self, instance: TaskDefinition, validated_data) -> TaskDefinition:
        instance.set_suspended(validated_data["suspended"], actor=validated_data.get("actor"))
        return instance

    def create(self, validated_data):
        raise NotImplementedError

    def to_representation(self, instance):
        return TaskDefinitionDetailSerializer(instance, context=self.context).data


class TaskChatLaunchSerializer(serializers.Serializer):
    chat_launchable = serializers.BooleanField(help_text=_("チャットから起動できるようにするか"))

    def validate(self, attrs):
        task: TaskDefinition = self.instance  # type: ignore[assignment]
        if attrs["chat_launchable"] and task.scope == TaskScope.SYSTEM:
            raise serializers.ValidationError(_("システムのタスクはチャットから起動できません"))
        return attrs

    def update(self, instance: TaskDefinition, validated_data) -> TaskDefinition:
        instance.set_chat_launchable(validated_data["chat_launchable"])
        return instance

    def create(self, validated_data):
        raise NotImplementedError

    def to_representation(self, instance):
        return TaskDefinitionDetailSerializer(instance, context=self.context).data


class LaunchableTaskSerializer(ReadOnlyModelSerializer):
    """チャットから起動できるタスク（入力欄の `/` の候補）。起動できる人には、名前と説明と、入力のフォームに要る項目の
    定義だけを見せる（依頼文・使うもの・出口等の定義の中身は、管理できる人だけ。authorization.md §5.3）"""

    id = serializers.CharField(source="uid", read_only=True)
    scope = serializers.ChoiceField(choices=TaskScope.choices, read_only=True)
    scope_display = serializers.CharField(source="get_scope_display", read_only=True)
    department_info = MinimumDepartmentSerializer(source="department", read_only=True, allow_null=True)
    description = serializers.CharField(source="current_revision.description", read_only=True)
    version = serializers.IntegerField(source="version_number", read_only=True, help_text=_("今の版"))
    inputs = TaskInputSerializer(source="current_revision.inputs", many=True, read_only=True)

    class Meta:
        model = TaskDefinition
        fields = [
            "id",
            "scope",
            "scope_display",
            "department_info",
            "name",
            "description",
            "version",
            "inputs",
        ]


class TaskSkillChoiceSerializer(ReadOnlyModelSerializer):
    """タスクの編集画面で選ぶSkillの候補（ID・名前・説明・範囲・版だけ。authorization.md §7.2）"""

    id = serializers.CharField(source="uid", read_only=True)
    scope_display = serializers.CharField(source="get_scope_display", read_only=True)
    department_info = MinimumDepartmentSerializer(source="department", read_only=True, allow_null=True)
    description = serializers.CharField(source="current_version.description", read_only=True)
    version = serializers.IntegerField(source="version_number", read_only=True, help_text=_("公開中の版"))
    versions = serializers.SerializerMethodField(help_text=_("固定できる版の番号（新しい順）"))

    class Meta:
        model = Skill
        fields = ["id", "name", "description", "scope", "scope_display", "department_info", "version", "versions"]

    def get_versions(self, obj: Skill) -> list[int]:
        return sorted((v.number for v in obj.versions.all()), reverse=True)


class InputValuesField(serializers.DictField):
    """入力の値。multipart/form-dataではJSONの文字列で送る"""

    def get_value(self, dictionary):
        if html.is_html_input(dictionary):
            return dictionary.get(self.field_name, empty)
        return super().get_value(dictionary)

    def to_internal_value(self, data):
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                raise serializers.ValidationError(_("JSONのオブジェクトで入力してください")) from None
        return super().to_internal_value(data)


class TaskRunCreateSerializer(serializers.Serializer):
    """手動実行の入力。型がファイルの項目があれば multipart/form-data で送り、`inputs` はJSONの文字列にして、
    ファイルは項目の名前をフィールドの名前にして付ける"""

    inputs = InputValuesField(
        child=serializers.JSONField(allow_null=True),
        required=False,
        default=dict,
        help_text=_(
            "入力の項目の名前と値。タスクの定義で決めた項目だけを受け付ける。multipart/form-dataではJSONの"
            "文字列にし、型がファイルの項目は項目の名前でファイルを付ける"
        ),
    )

    def validate(self, attrs):
        files: dict[str, InputFile] = {}
        data = self.initial_data
        for name, items in data.lists() if hasattr(data, "lists") else ():
            uploaded = [i for i in items if isinstance(i, UploadedFile)]
            if not uploaded:
                if name != "inputs":
                    # 文字の値は inputs に入れる。ほかのフィールドを黙って捨てない
                    error = _("ファイルを送るか、値は inputs に入れて送ってください")
                    raise serializers.ValidationError({"inputs": {name: error}})
                continue
            if len(items) > 1 or name == "inputs":
                # 2つ目のファイルや、ファイルと一緒に送った文字を黙って捨てない
                raise serializers.ValidationError({"inputs": {name: _("1つの項目にはファイルを1つだけ送ってください")}})
            limit = settings.YORIKI_UPLOAD_MAX_MB
            if (uploaded[0].size or 0) > limit * 1024 * 1024:
                raise serializers.ValidationError(
                    {"inputs": {name: _("ファイルが大きすぎます（%(limit)sMBまで）") % {"limit": limit}}}
                )
            files[name] = InputFile(name=uploaded[0].name or "file", upload=uploaded[0])
        if len(files) > (limit := settings.YORIKI_ATTACHMENTS_PER_MESSAGE):
            raise serializers.ValidationError(_("ファイルは%(limit)s個までです") % {"limit": limit})
        if both := set(files) & set(attrs["inputs"]):
            errors = {name: _("値とファイルの両方が送られました") for name in both}
            raise serializers.ValidationError({"inputs": errors})
        attrs["inputs"] = {**attrs["inputs"], **files}
        return attrs


class TriggerInputSerializer(serializers.Serializer):
    name = serializers.RegexField(checks.INPUT_NAME_RE, help_text=_("タスクの入力の項目の名前"))
    path = serializers.CharField(max_length=200, help_text=_("payloadの中の場所（JSONのpath。例：$.data.vendor_name）"))

    def validate_path(self, value: str) -> str:
        try:
            parse_path(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from exc
        return value


class TriggerTaskInputSerializer(serializers.Serializer):
    """入口の画面に出すタスクの入力の項目（取り出しの設定に要る名前・表示名・型・必須と、スケジュールの値の入力に要る
    説明・選択肢・文字数の上限）"""

    name = serializers.CharField(read_only=True)
    label = serializers.CharField(read_only=True)  # type: ignore[assignment]
    type = serializers.ChoiceField(choices=TaskInputType.choices, read_only=True)
    required = serializers.BooleanField(read_only=True, default=False)  # type: ignore[assignment]
    description = serializers.CharField(read_only=True, default="")
    choices = serializers.ListField(child=serializers.CharField(), read_only=True, default=list)
    max_length = serializers.IntegerField(read_only=True, allow_null=True, default=None)


class TriggerTaskSerializer(ReadOnlyModelSerializer):
    """入口の画面に出すタスク（名前と範囲と入力の項目。項目の取り出しの設定に使う）"""

    id = serializers.CharField(source="uid", read_only=True)
    scope_display = serializers.CharField(source="get_scope_display", read_only=True)
    department = MinimumDepartmentSerializer(read_only=True, allow_null=True)
    inputs = TriggerTaskInputSerializer(source="current_revision.inputs", many=True, read_only=True)

    class Meta:
        model = TaskDefinition
        fields = ["id", "name", "scope", "scope_display", "department", "suspended", "inputs"]


def _check_trigger_inputs(value: list[dict[str, str]]) -> list[dict[str, str]]:
    """項目の取り出しの数と重複（入口の保存と、サンプルを試すときに共通）"""
    if len(value) > checks.MAX_INPUTS:
        raise serializers.ValidationError(_("取り出す項目は%(limit)s個までです") % {"limit": checks.MAX_INPUTS})
    if len({i["name"] for i in value}) != len(value):
        raise serializers.ValidationError(_("同じ項目を2回指定しています"))
    return [{"name": i["name"], "path": i["path"]} for i in value]


def unknown_trigger_inputs(task: TaskDefinition, mappings: list[dict[str, str]]) -> list[str]:
    """タスクの今の版にない項目の名前（入口の保存と、サンプルを試すときに断る）"""
    names = {i["name"] for i in (task.current_revision.inputs if task.current_revision else [])}
    return [i["name"] for i in mappings if i["name"] not in names]


class TriggerBindingSerializer(serializers.ModelSerializer):
    """入口の作成と表示（タスクを管理できる人。authorization.md §5.5）。受け取り方は今の版の値を平らに出す。

    タスクはURLで決まり、変えない（付け替えるときは入口を作り直す。作成ではビューが `context["task"]` に入れる）。
    鍵は作成時と作り直したときに一度だけ返す。更新では、編集を始めた時点の `version` を送り、その間に他の人が版を
    作っていたら409になる
    """

    id = serializers.CharField(source="uid", read_only=True)
    extension = serializers.ChoiceField(
        choices=TRIGGER_EXTENSION_CHOICES,
        required=False,
        default=builtin.WEBHOOK_TRIGGER,
        help_text=_("種類（Webhookか、スケジュール）。作成のときだけ決め、変えない。個人のタスクはスケジュールだけ"),
    )
    extension_name = serializers.CharField(read_only=True)
    task: "serializers.SlugRelatedField[TaskDefinition]" = serializers.SlugRelatedField(
        slug_field="uid", read_only=True
    )
    task_info = TriggerTaskSerializer(source="task", read_only=True)
    name = serializers.CharField(max_length=100)
    auth = serializers.ChoiceField(
        choices=TriggerAuth.choices,
        required=False,
        default=TriggerAuth.KEY,
        help_text=_(
            "Webhookの認証（鍵か署名。design.md §4.2）。作成のときだけ決め、変えない。スケジュールの入口では使わない"
        ),
    )
    auth_display = serializers.CharField(source="get_auth_display", read_only=True)
    secret = serializers.CharField(
        max_length=500,
        required=False,
        allow_blank=True,
        write_only=True,
        trim_whitespace=False,
        help_text=_(
            "署名の入口の作成：送り元が作った秘密（前後の空白も含めてそのまま使う）。空ならYorikiが作り、応答で一度だけ返す"
        ),
    )
    hourly_receipts_limit = serializers.IntegerField(
        min_value=1,
        required=False,
        allow_null=True,
        default=None,
        help_text=_("Webhook：1時間あたりの受付回数の上限（版の外。空なら無制限。超えたら429）"),
    )
    version = serializers.IntegerField(
        source="version_number",
        min_value=0,
        required=False,
        help_text=_("今の版。更新では、編集を始めた時点の値を送る（作成では送らない）"),
    )
    event_id_path = serializers.CharField(
        source="current_revision.event_id_path",
        max_length=200,
        required=False,
        allow_blank=True,
        default="",
        help_text=_(
            "重複の判定に使う送り元のイベントIDの場所（JSONのpath）。空なら Idempotency-Key ヘッダーか、推奨の形式の "
            "event_id。どれもなければ重複を判定せず、送り元が再送すると二重に実行する"
        ),
    )
    inputs = TriggerInputSerializer(
        source="current_revision.inputs",
        many=True,
        required=False,
        default=list,
        help_text=_("項目の取り出し。空なら推奨の形式の inputs をそのまま使う。型と必須かはタスクの入力の項目で決まる"),
    )
    max_payload_bytes = serializers.IntegerField(
        source="current_revision.max_payload_bytes",
        min_value=1024,
        max_value=MAX_PAYLOAD_BYTES,
        required=False,
        default=DEFAULT_MAX_PAYLOAD_BYTES,
        help_text=_("payloadの大きさの上限（バイト。既定1MiB、最大10MiB）"),
    )
    signature_header = serializers.CharField(
        source="current_revision.signature_header",
        max_length=100,
        required=False,
        allow_blank=True,
        default="",
        help_text=_("本文の署名：署名を入れるヘッダーの名前（例 X-Hub-Signature-256）"),
    )
    signature_encoding = serializers.ChoiceField(
        source="current_revision.signature_encoding",
        choices=[("", ""), *SignatureEncoding.choices],
        required=False,
        allow_blank=True,
        default="",
        help_text=_("本文の署名：署名の書き方（hex・base64。空ならhex）"),
    )
    signature_prefix = serializers.CharField(
        source="current_revision.signature_prefix",
        max_length=50,
        required=False,
        allow_blank=True,
        default="",
        trim_whitespace=False,
        help_text=_("本文の署名：署名の前に付く文字（例 sha256=。なければ空）"),
    )
    schedule = serializers.CharField(
        source="current_revision.schedule",
        max_length=100,
        required=False,
        allow_blank=True,
        default="",
        help_text=_("スケジュール：cron式（分・時・日・月・曜日。基盤のタイムゾーンで解釈する）"),
    )
    input_values = serializers.DictField(
        source="current_revision.input_values",
        child=serializers.JSONField(allow_null=True),
        required=False,
        default=dict,
        help_text=_("スケジュール：タスクの入力の項目ごとの固定の値（ファイルの項目には渡せない）"),
    )
    unattended_connectors = serializers.BooleanField(
        source="current_revision.unattended_connectors",
        required=False,
        default=False,
        help_text=_("個人のタスクのスケジュール：本人の個人Connectorを無人で使う（authorization.md §6）"),
    )
    next_fire_at = serializers.DateTimeField(
        read_only=True, allow_null=True, help_text=_("スケジュール：次の予定時刻（停止中・実行される日がなければ空）")
    )
    upcoming = serializers.SerializerMethodField(help_text=_("スケジュール：これから動く時刻（5回分）"))
    change_reason = serializers.CharField(max_length=500, required=False, allow_blank=True, write_only=True)
    url = serializers.SerializerMethodField(help_text=_("送り元に設定するURL（/api/ からのパス）。スケジュールでは空"))
    created_by = MinimumUserSerializer(read_only=True)
    key_created_by = MinimumUserSerializer(read_only=True, allow_null=True)
    key_needs_rotation = serializers.BooleanField(read_only=True, help_text=KEY_NEEDS_ROTATION_HELP)

    class Meta:
        model = TriggerBinding
        fields = [
            "id",
            "extension",
            "extension_name",
            "task",
            "task_info",
            "name",
            "auth",
            "auth_display",
            "secret",
            "hourly_receipts_limit",
            "suspended",
            "version",
            *TRIGGER_REVISION_FIELDS,
            "next_fire_at",
            "upcoming",
            "change_reason",
            "url",
            "key_prefix",
            "key_rotated",
            "key_created_by",
            "key_needs_rotation",
            "created_by",
            "created",
            "updated",
        ]
        read_only_fields = ["suspended", "key_prefix", "key_rotated", "created", "updated"]

    def get_url(self, obj: TriggerBinding) -> str:
        if obj.is_schedule:
            return ""
        return f"/api/hooks/v1/tasks/{obj.task.uid}/"

    @extend_schema_field(serializers.ListField(child=serializers.DateTimeField()))
    def get_upcoming(self, obj: TriggerBinding) -> list[str]:
        if not obj.is_schedule or obj.current_revision is None or obj.suspended:
            return []
        try:
            spec = parse_cron(obj.current_revision.schedule)
        except CronError:
            return []
        return [serializers.DateTimeField().to_representation(t) for t in spec.upcoming(timezone.now(), UPCOMING)]

    def validate_schedule(self, value: str) -> str:
        if not value.strip():
            return ""
        try:
            return parse_cron(value).expression
        except CronError as exc:
            raise serializers.ValidationError(str(exc)) from exc

    def validate_inputs(self, value: list[dict[str, str]]) -> list[dict[str, str]]:
        return _check_trigger_inputs(value)

    def validate_event_id_path(self, value: str) -> str:
        if value:
            try:
                parse_path(value)
            except ValueError as exc:
                raise serializers.ValidationError(str(exc)) from exc
        return value

    def validate(self, attrs):
        if self.instance is None:
            task: TaskDefinition = self.context["task"]
            extension = attrs.get("extension", builtin.WEBHOOK_TRIGGER)
            if extension == SCHEDULE_TRIGGER:
                pass  # スケジュールはどの範囲のタスクにも付けられる（authorization.md §5.5）
            elif task.scope not in WEBHOOK_TASK_SCOPES:
                raise serializers.ValidationError({"task": _("個人のタスクには、Webhookの入口を付けられません")})
            # 停止中・廃止予定のPluginの入口は新しく作らない（design.md §3.11.1）
            elif builtin.WEBHOOK_TRIGGER not in registry.available_ids(ExtensionType.TRIGGER, for_new=True):
                raise serializers.ValidationError(_("Webhookの入口は今は作れません（Pluginが停止中等）"))
        else:
            if "version_number" not in attrs:
                raise serializers.ValidationError({"version": _("編集を始めた時点の版を送ってください")})
            task = self.instance.task
            # 種類と認証は作成のときだけ決める（秘密は作り直しで変える）
            attrs.pop("extension", None)
            attrs.pop("auth", None)
            attrs.pop("secret", None)
            extension = self.instance.extension
        if "name" in attrs:
            attrs["name"] = attrs["name"].strip()
        sent = attrs.pop("current_revision", {})
        current = self.instance.current_revision if self.instance else None
        content = {
            name: sent[name] if name in sent else getattr(current, name, _revision_default(name))
            for name in TRIGGER_REVISION_FIELDS
        }
        if extension == SCHEDULE_TRIGGER:
            attrs["content"] = _schedule_content(
                task, content, check_inputs=self.instance is None or "input_values" in sent
            )
            attrs.pop("auth", None)
            attrs.pop("secret", None)
            attrs.pop("hourly_receipts_limit", None)
            return attrs
        content.update({"schedule": "", "input_values": {}, "unattended_connectors": False})
        auth = self.instance.auth if self.instance else attrs.get("auth", TriggerAuth.KEY)
        content.update(_signature_content(auth, content))
        if self.instance is None:
            secret = attrs.get("secret", "")
            if auth not in SIGNATURE_AUTHS:
                attrs["secret"] = ""
            elif secret and (error := check_secret(auth, secret)):
                raise serializers.ValidationError({"secret": error})
        # タスクの今の版にない項目は取り出せない。確かめるのは作成時と取り出しを送ったときだけ（タスクから項目を
        # 消した後も、名前や上限は変えられるように。消した項目の取り出しは受付時に使わない）
        sent_inputs = sent.get("inputs", []) if self.instance else content["inputs"]
        if unknown := unknown_trigger_inputs(task, sent_inputs):
            raise serializers.ValidationError(
                {"inputs": _("タスクにない項目です：%(names)s") % {"names": ", ".join(unknown)}}
            )
        attrs["content"] = content
        return attrs

    @transaction.atomic
    def create(self, validated_data) -> TriggerBinding:
        # タスクの削除・通知先の変更と直列にしてから確かめる
        task = (
            TaskDefinition.objects.select_for_update(of=("self",))
            .select_related("current_revision")
            .get(pk=self.context["task"].pk)
        )
        if task.deleted:
            raise Conflict()
        _check_failure_notice(task)
        _check_name(task, validated_data["name"])
        binding, key = TriggerBinding.create_with_revision(
            task=task,
            name=validated_data["name"],
            actor=validated_data["actor"],
            change_reason=validated_data.get("change_reason", ""),
            content=validated_data["content"],
            extension=validated_data.get("extension", builtin.WEBHOOK_TRIGGER),
            auth=validated_data.get("auth", TriggerAuth.KEY),
            secret=validated_data.get("secret", ""),
            hourly_receipts_limit=validated_data.get("hourly_receipts_limit"),
        )
        binding.issued_key = key or None  # type: ignore[attr-defined]
        return binding

    @transaction.atomic
    def update(self, instance: TriggerBinding, validated_data) -> TriggerBinding:
        task = (
            TaskDefinition.objects.select_for_update(of=("self",))
            .select_related("current_revision")
            .get(pk=instance.task_id)
        )
        _check_failure_notice(task)
        try:
            instance.revise(
                actor=validated_data["actor"],
                expected_version=validated_data["version_number"],
                change_reason=validated_data.get("change_reason", ""),
                **validated_data["content"],
            )
        except VersionConflict as exc:
            raise Conflict() from exc
        fields = ["current_revision", "updated"]
        if "name" in validated_data:
            _check_name(task, validated_data["name"], exclude=instance)
            instance.name = validated_data["name"]
            fields.append("name")
        if "hourly_receipts_limit" in validated_data and not instance.is_schedule:
            instance.hourly_receipts_limit = validated_data["hourly_receipts_limit"]
            fields.append("hourly_receipts_limit")
        instance.save(update_fields=fields)
        return instance


def _check_name(task: TaskDefinition, name: str, exclude: TriggerBinding | None = None) -> None:
    """1つのタスクの中で入口の名前を重ねない（消した入口は除く。design.md §4.2）。タスクの行をロックしてから呼ぶ"""
    others = TriggerBinding.objects.alive().filter(task=task, name=name)
    if exclude is not None:
        others = others.exclude(pk=exclude.pk)
    if others.exists():
        raise serializers.ValidationError({"name": _("このタスクには、同じ名前の入口があります")})


def _signature_content(auth: str, content: dict[str, Any]) -> dict[str, str]:
    """署名の形の設定（入口の版）。本文の署名ではヘッダーの名前が必須で、書き方の既定はhex。ほかの入口では空"""
    if auth != TriggerAuth.HMAC:
        return {"signature_header": "", "signature_encoding": "", "signature_prefix": ""}
    header = (content.get("signature_header") or "").strip()
    if not header:
        raise serializers.ValidationError({"signature_header": _("署名を入れるヘッダーの名前を入力してください")})
    if not all(33 <= ord(c) <= 126 and c not in '()<>@,;:\\"/[]?={}' for c in header):
        raise serializers.ValidationError({"signature_header": _("ヘッダーの名前に使えない文字があります")})
    # Authorization のある要求は鍵で認証する（署名を照らさない）ので、署名のヘッダーにできない
    if header.lower() == "authorization":
        raise serializers.ValidationError({"signature_header": _("Authorization は署名のヘッダーにできません")})
    return {
        "signature_header": header,
        "signature_encoding": content.get("signature_encoding") or SignatureEncoding.HEX,
        "signature_prefix": content.get("signature_prefix") or "",
    }


def _check_failure_notice(task: TaskDefinition) -> None:
    """入口（Webhook・スケジュール）で起動するタスクは、失敗を知らせる先が必須（design.md §4.2）。タスクの行をロック
    してから呼ぶ"""
    if task.current_revision is None or not checks.notifies_failure(task.current_revision):
        raise serializers.ValidationError(
            {
                "task": _(
                    "入口（Webhook・スケジュール）で起動するタスクには、失敗（run.failed）を知らせる通知先か、"
                    "対話の出口が必要です。タスクの結果の通知か対話の出口を設定してください"
                )
            }
        )


# 入口の画面に出す、これから動く時刻の数
UPCOMING = 5


# 入口の版の項目の既定値（作成時の、送られなかった項目）
REVISION_DEFAULTS: dict[str, Any] = {
    "event_id_path": "",
    "inputs": [],
    "max_payload_bytes": DEFAULT_MAX_PAYLOAD_BYTES,
    "signature_header": "",
    "signature_encoding": "",
    "signature_prefix": "",
    "schedule": "",
    "input_values": {},
    "unattended_connectors": False,
}


def _revision_default(name: str) -> Any:
    value = REVISION_DEFAULTS[name]
    return type(value)() if isinstance(value, list | dict) else value


def schedule_input_errors(task: TaskDefinition, values: dict[str, Any]) -> dict[str, str]:
    """スケジュールの入力の値の誤り（項目ごと）。タスクの今の版の項目で確かめる。ファイルの項目には値を渡せず、
    必須のファイルの項目があるタスクには付けられない（design.md §4.2）"""
    definitions = task.current_revision.inputs if task.current_revision else []
    files = {d["name"]: d for d in definitions if d.get("type") == TaskInputType.FILE}
    errors: dict[str, str] = {}
    for name, definition in files.items():
        if name in values:
            errors[name] = str(_("ファイルの項目には、スケジュールで値を渡せません"))
        elif definition.get("required"):
            errors[name] = str(_("必須のファイルの項目があるタスクは、スケジュールで動かせません"))
    _cleaned, value_errors = clean_inputs(
        [d for d in definitions if d["name"] not in files], {k: v for k, v in values.items() if k not in files}
    )
    return {**{k: str(v) for k, v in value_errors.items()}, **errors}


def _schedule_content(task: TaskDefinition, content: dict[str, Any], *, check_inputs: bool) -> dict[str, Any]:
    """スケジュールの入口の版の中身。cron式は必須。入力の値は作成時と送ったときに確かめる（タスクの項目を変えた後も、
    名前やcron式は変えられるように。受付時にも確かめ直す）。無人の設定は個人のタスクだけ"""
    if not content["schedule"]:
        raise serializers.ValidationError({"schedule": _("いつ動かすか（cron式）を入力してください")})
    values = content["input_values"] or {}
    if check_inputs and (errors := schedule_input_errors(task, values)):
        raise serializers.ValidationError({"input_values": errors})
    unattended = bool(content["unattended_connectors"]) and task.scope == TaskScope.PERSONAL
    return {
        # Webhookの項目は既定のまま
        "event_id_path": "",
        "inputs": [],
        "max_payload_bytes": DEFAULT_MAX_PAYLOAD_BYTES,
        "signature_header": "",
        "signature_encoding": "",
        "signature_prefix": "",
        "schedule": content["schedule"],
        "input_values": values,
        "unattended_connectors": unattended,
    }


class TriggerBindingUpdateSerializer(TriggerBindingSerializer):
    """入口の更新"""

    class Meta(TriggerBindingSerializer.Meta):
        pass

    def get_fields(self):
        # 部分更新でも、省いた項目に既定値を入れて今の版を上書きしないようにする
        fields = super().get_fields()
        for field in fields.values():
            if not field.read_only:
                field.required = False
                field.default = serializers.empty
        return fields


class TriggerBindingListTaskSerializer(ReadOnlyModelSerializer):
    """入口の一覧に出すタスク（名前・範囲・部門だけ。定義は返さない）"""

    scope_display = serializers.CharField(source="get_scope_display", read_only=True)
    department = MinimumDepartmentSerializer(read_only=True, allow_null=True)

    class Meta:
        model = TaskDefinition
        fields = ["name", "scope", "scope_display", "department"]


class TriggerBindingListSerializer(ReadOnlyModelSerializer):
    """発行済みの入口の一覧（`task.view_triggerbinding` を持つ人。authorization.md §5.5）。取り出しの設定、受付の履歴、
    タスクの定義は返さない"""

    id = serializers.CharField(source="uid", read_only=True)
    task_info = TriggerBindingListTaskSerializer(source="task", read_only=True)
    created_by = MinimumUserSerializer(read_only=True)
    key_created_by = MinimumUserSerializer(read_only=True, allow_null=True)
    key_needs_rotation = serializers.BooleanField(read_only=True, help_text=KEY_NEEDS_ROTATION_HELP)
    auth_display = serializers.CharField(source="get_auth_display", read_only=True)

    extension_name = serializers.CharField(read_only=True)

    class Meta:
        model = TriggerBinding
        fields = [
            "id",
            "extension",
            "extension_name",
            "name",
            "task_info",
            "next_fire_at",
            "auth",
            "auth_display",
            "key_prefix",
            "suspended",
            "created_by",
            "created",
            "key_created_by",
            "key_rotated",
            "key_needs_rotation",
        ]


class TriggerBindingKeySerializer(TriggerBindingSerializer):
    """作成・鍵の作り直しの応答。鍵はこのときだけ返す（再表示はできない）"""

    key = serializers.CharField(
        source="issued_key",
        read_only=True,
        allow_null=True,
        help_text=_(
            "入口の鍵か、Yorikiが作った署名の秘密。いま一度だけ表示する（スケジュールの入口と、秘密を貼った署名の"
            "入口では空）"
        ),
    )

    class Meta(TriggerBindingSerializer.Meta):
        fields = [*TriggerBindingSerializer.Meta.fields, "key"]


class TriggerPreviewValueSerializer(serializers.Serializer):
    name = serializers.CharField()
    value = serializers.JSONField(help_text=_("確かめた後の値（受付時にタスクの入力になる値）"))


class TriggerPreviewErrorSerializer(serializers.Serializer):
    name = serializers.CharField()
    message = serializers.CharField()


class TriggerPreviewOutcome(models.TextChoices):
    """サンプルの要求を受付がどうするか"""

    ACCEPTED = "accepted", _("受け付ける")
    REFUSED = "refused", _("断る")
    # 必須のファイルの項目があり、JSONのサンプルでは確かめられない（ファイルはmultipartで付けるため）
    UNCONFIRMED = "unconfirmed", _("確かめられない")


class TriggerPreviewSerializer(serializers.Serializer):
    """サンプルのpayloadで取り出しを試す（design.md §4.2）。保存していない受け取り方（イベントIDの場所・項目の
    取り出し）で試せるように、それらも送れる（送らなければ今の版の値）。受付と同じ処理（payloadの読み取り、重複の
    キー、項目の取り出しと確かめ）を通し、何も保存しない。payloadはJSONだけ（ファイルはmultipartで付けるので、型が
    ファイルの項目は試せない）。

    名前は項目の名前のまま返すため、値と誤りは名前のキーの辞書ではなく並びにする（APIクライアントのcamelCaseの
    変換で名前を変えない）"""

    sample = serializers.CharField(
        max_length=MAX_PAYLOAD_BYTES,
        trim_whitespace=False,
        write_only=True,
        help_text=_("サンプルのpayload（JSON）"),
    )
    event_id_path = serializers.CharField(
        max_length=200,
        required=False,
        allow_blank=True,
        write_only=True,
        help_text=_("イベントIDの場所。送らなければ今の版の値"),
    )
    inputs = TriggerInputSerializer(
        many=True, required=False, write_only=True, help_text=_("項目の取り出し。送らなければ今の版の値")
    )
    max_payload_bytes = serializers.IntegerField(
        min_value=1024,
        max_value=MAX_PAYLOAD_BYTES,
        required=False,
        write_only=True,
        help_text=_("payloadの大きさの上限（バイト）。送らなければ今の版の値"),
    )

    outcome = serializers.ChoiceField(
        choices=TriggerPreviewOutcome.choices,
        read_only=True,
        help_text=_(
            "受付がこの要求をどうするか（入口・タスクの停止、payloadを読めない・イベントIDを使えない・項目の誤りが"
            "あれば断る。ほかに断る理由がなく、必須のファイルの項目か、タスクの定義に断られうる設定があれば確かめられない）"
        ),
    )
    format_error = serializers.CharField(read_only=True, help_text=_("payloadを読めなかった理由（読めたら空）"))
    event_id = serializers.CharField(
        read_only=True, allow_null=True, help_text=_("重複の判定に使うイベントID（なければnull）")
    )
    event_id_error = serializers.CharField(read_only=True, help_text=_("イベントIDを使えない理由（使えれば空）"))
    values = TriggerPreviewValueSerializer(many=True, read_only=True)
    input_errors = TriggerPreviewErrorSerializer(
        many=True, read_only=True, help_text=_("項目ごとの誤り（受付では400で断られる）")
    )
    file_inputs = serializers.ListField(
        child=serializers.CharField(), read_only=True, help_text=_("型がファイルの項目（試せない）")
    )
    required_file_inputs = serializers.ListField(
        child=serializers.CharField(), read_only=True, help_text=_("型がファイルの必須の項目")
    )
    run_problems = serializers.ListField(
        child=serializers.CharField(),
        read_only=True,
        help_text=_(
            "入口・タスクの今の状態で、受付が断る・断りうる理由。入口・タスクの停止は断る。タスクの定義が保存のときの"
            "検査に通らない理由（Skillの停止等）は断りうる"
        ),
    )
    duplicate = serializers.BooleanField(
        read_only=True,
        help_text=_("前に受け付けた要求と同じ（送ると前のRunを返し、新しいRunは作らない）"),
    )
    prompt = serializers.CharField(
        read_only=True,
        allow_null=True,
        help_text=_("埋め込んだ後のプロンプト（断る要求ではnull）"),
    )

    def validate_event_id_path(self, value: str) -> str:
        if value:
            try:
                parse_path(value)
            except ValueError as exc:
                raise serializers.ValidationError(str(exc)) from exc
        return value

    def validate_inputs(self, value: list[dict[str, str]]) -> list[dict[str, str]]:
        return _check_trigger_inputs(value)  # 保存できない取り出しでは試さない（保存と同じく400）

    def preview(self, binding: TriggerBinding) -> dict[str, Any]:
        """受付（task.dispatch.receive_webhook()）と同じ順で確かめる：入口の停止 → payload → 前の受付との重複（同じ
        要求なら、ここで前のRunを返して終わる） → 入口の受付頻度 → タスクの状態とRunを始められるか → 項目"""
        data = self.validated_data
        task = binding.task
        # 送った取り出しは保存と同じく、タスクの今の版にない項目を断る（保存できない受け取り方では試さない）
        if "inputs" in data and (unknown := unknown_trigger_inputs(task, data["inputs"])):
            raise serializers.ValidationError(
                {"inputs": _("タスクにない項目です：%(names)s") % {"names": ", ".join(unknown)}}
            )
        revision = task.current_revision
        current = binding.current_revision
        definitions = revision.inputs if revision else []
        files = [d for d in definitions if d["type"] == TaskInputType.FILE]
        refusals: list[str] = []
        if binding.suspended or current is None:
            refusals.append(str(_("この入口は停止中です")))
        elif not registry.is_available(binding.extension):
            refusals.append(str(_("入口の種類（Plugin）が停止中です")))
        result: dict[str, Any] = {
            "outcome": TriggerPreviewOutcome.REFUSED,
            "format_error": "",
            "event_id": None,
            "event_id_error": "",
            "values": [],
            "input_errors": [],
            "file_inputs": [d["name"] for d in files],
            "required_file_inputs": [d["name"] for d in files if d.get("required")],
            "run_problems": refusals,
            "duplicate": False,
            "prompt": None,
        }
        # 対にならないサロゲートは、サンプルの欄（CharField）が400で断るので、ここではUTF-8にできる
        body = data["sample"].encode()
        limit = data.get("max_payload_bytes", current.max_payload_bytes if current else DEFAULT_MAX_PAYLOAD_BYTES)
        if len(body) > limit:
            result["format_error"] = _("payloadが上限（%(limit)sバイト）を超えています") % {"limit": limit}
            return result
        try:
            payload = parse_payload(body, "application/json")
        except PayloadError as exc:
            result["format_error"] = exc.detail
            return result
        try:
            key = dedup_key(payload, data.get("event_id_path", current.event_id_path if current else ""), None)
            result["event_id"] = key.split(":", 1)[1] if key else None
            # 前の受付との重複（受付と同じ判定。読むだけ）。同じ要求なら、タスクの状態や項目によらず前のRunを返す
            if not refusals and received_run(binding, key, payload, None) is not None:
                result["duplicate"] = True
                result["outcome"] = TriggerPreviewOutcome.ACCEPTED
                return result
        except PayloadError as exc:
            if exc.code == "event_id_reused":  # 同じイベントIDで違う内容は409で断る
                refusals.append(exc.detail)
            else:
                result["event_id_error"] = exc.detail
        doubts: list[str] = []
        if not refusals:
            task_refusals, doubts = _run_problems(binding)
            refusals += task_refusals
            result["run_problems"] = [*refusals, *doubts]
        mappings = data.get("inputs", current.inputs if current else [])
        cleaned, errors, absent_files = _preview_inputs(payload, mappings, definitions)
        order = [d["name"] for d in definitions]
        result["values"] = [{"name": name, "value": cleaned[name]} for name in order if name in cleaned]
        # 誤りは項目の定義の順に並べ、定義にない項目（推奨の形式の inputs で送られたもの）は最後に置く
        ranked = sorted(errors.items(), key=lambda e: order.index(e[0]) if e[0] in order else len(order))
        result["input_errors"] = [{"name": name, "message": message} for name, message in ranked]
        if refusals or result["event_id_error"] or errors:
            return result  # 断る要求ではRunを作らないので、プロンプトもない（欠けた値で埋めたものを見せない）
        unconfirmed = bool(doubts) or bool(absent_files & set(result["required_file_inputs"]))
        result["outcome"] = TriggerPreviewOutcome.UNCONFIRMED if unconfirmed else TriggerPreviewOutcome.ACCEPTED
        if revision is not None:
            result["prompt"] = render(revision.prompt_template, cleaned)
        return result


def _run_problems(binding: TriggerBinding) -> tuple[list[str], list[str]]:
    """重複の判定の後に受付が断る理由と、断りうる理由。入口の受付頻度 → タスクの状態とRunを始められるか"""
    if receipt_limit_reached(binding):
        return [str(_("この入口の1時間あたりの受付回数の上限に達しています"))], []
    return _task_problems(binding.task)


def _task_problems(task: TaskDefinition) -> tuple[list[str], list[str]]:
    """タスクの今の状態で、受付が断る理由と、断りうる理由。

    断るのは、タスクの停止等と、Runを始められないもの（モデル設定・実行環境・Skill・Connector・通知先。受付と同じ
    task.dispatch.plan_run()）。断りうるのは、定義が保存のときの検査に通らないもの（受付は断らないものもある。受付時に
    既定に戻すeffort等）"""
    revision = task.current_revision
    if problem := checks.task_problem(task) or ("" if task.in_service() else _("タスクの今の版がありません")):
        return [str(problem)], []
    assert revision is not None  # in_service() が確かめた
    try:
        plan_run(task, revision, lock=False)  # 読むだけ（受付を待たせない）
    except CannotRun as exc:
        return [str(exc)], []
    content = {name: getattr(revision, name) for name in REVISION_FIELDS}
    return [], [str(m) for messages in checks.content_errors(task, content).values() for m in messages]


def _preview_inputs(
    payload, mappings: list[dict[str, str]], definitions: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, str], set[str]]:
    """受付と同じく項目を取り出して確かめる。（確かめた値、項目ごとの誤り、値のないファイルの項目）。

    型がファイルの項目は、JSONに値があれば受付と同じく断る（JSONの値はファイルの項目の値にしない）。値がない（null・
    空を含む）項目は、multipartで付けるファイルを指すので、ここでは確かめない"""
    values = input_values(payload, mappings, definitions)
    absent_files = {
        d["name"] for d in definitions if d["type"] == TaskInputType.FILE and values.get(d["name"]) in (None, "")
    }
    cleaned, errors = clean_inputs(
        [d for d in definitions if d["name"] not in absent_files],
        {name: value for name, value in values.items() if name not in absent_files},
    )
    return cleaned, errors, absent_files


class TriggerBindingStateSerializer(serializers.Serializer):
    """停止・再開・鍵の作り直し（本文なし。署名の入口の秘密の作り直しでは、送り元が作った秘密を送れる）"""

    secret = serializers.CharField(
        max_length=500,
        required=False,
        allow_blank=True,
        write_only=True,
        trim_whitespace=False,
        help_text=_("署名の入口：送り元が作った秘密（そのまま使う）。空ならYorikiが作り、応答で一度だけ返す"),
    )

    def validate_secret(self, value: str) -> str:
        instance = self.instance
        if value and isinstance(instance, TriggerBinding):
            if not instance.is_signature:
                raise serializers.ValidationError(_("鍵の入口には秘密を送れません"))
            if error := check_secret(instance.auth, value):
                raise serializers.ValidationError(error)
        return value

    def update(self, instance: TriggerBinding, validated_data) -> TriggerBinding:
        if "suspended" in validated_data:
            current = (
                TriggerBinding.objects.select_for_update(of=("self",))
                .select_related("current_revision")
                .get(pk=instance.pk)
            )
            fields = ["suspended", "updated"]
            if current.suspended and not validated_data["suspended"] and current.is_schedule:
                # 停止の間の予定は飛ばし、次の予定時刻を今から計算し直す（design.md §4.2）
                current.next_fire_at = current.schedule_next()
                fields.append("next_fire_at")
            current.suspended = validated_data["suspended"]
            current.save(update_fields=fields)
            instance.suspended, instance.next_fire_at = current.suspended, current.next_fire_at
        if validated_data.get("rotate_key"):
            key = instance.rotate_key(actor=validated_data["actor"], secret=validated_data.get("secret", ""))
            instance.issued_key = key or None  # type: ignore[attr-defined]
        return instance

    def create(self, validated_data):
        raise NotImplementedError


class SchedulePreviewSerializer(serializers.Serializer):
    """cron式から、これから動く時刻を出す（保存しない。入口の画面で入力しながら確かめる）"""

    schedule = serializers.CharField(max_length=200, write_only=True)
    upcoming = serializers.ListField(child=serializers.DateTimeField(), read_only=True)
    error = serializers.CharField(read_only=True, help_text=_("読めない・実行される日がない式の理由（読めたら空）"))

    def preview(self) -> dict[str, Any]:
        try:
            spec = parse_cron(self.validated_data["schedule"])
        except CronError as exc:
            return {"upcoming": [], "error": str(exc)}
        return {"upcoming": spec.upcoming(timezone.now(), UPCOMING), "error": ""}


class TriggerBindingRevisionSerializer(ReadOnlyModelSerializer):
    id = serializers.CharField(source="uid", read_only=True)
    inputs = TriggerInputSerializer(many=True, read_only=True)
    created_by = MinimumUserSerializer(read_only=True)

    class Meta:
        model = TriggerBindingRevision
        fields = ["id", "number", *TRIGGER_REVISION_FIELDS, "change_reason", "created_by", "created"]


class TriggerReceiptSerializer(ReadOnlyModelSerializer):
    """入口の受付の履歴（タスクを管理できる人）。Runの結果・ログはタスクのRunのAPIで見る"""

    id = serializers.CharField(source="uid", read_only=True)
    binding_version = serializers.IntegerField(source="binding_revision.number", read_only=True)
    run = serializers.CharField(
        source="run.uid", read_only=True, allow_null=True, help_text=_("実行を削除していれば空（design.md §8）")
    )
    run_status = serializers.ChoiceField(
        source="run.status", choices=RunStatus.choices, read_only=True, allow_null=True
    )
    run_status_display = serializers.CharField(source="run.get_status_display", read_only=True, allow_null=True)

    class Meta:
        model = TriggerReceipt
        fields = [
            "id",
            "binding_version",
            "dedup_key",
            "payload_size",
            "content_type",
            "run",
            "run_status",
            "run_status_display",
            "scheduled_for",
            "skipped",
            "failure",
            "created",
        ]

    def to_representation(self, instance):
        if instance.run is None or instance.run.conversation.deleted:
            # 消した実行は誰にも見せない（design.md §8）
            return {**super().to_representation(instance), "run": None, "run_status": None, "run_status_display": None}
        return super().to_representation(instance)


class TaskRunReceiptSerializer(ReadOnlyModelSerializer):
    """入口から起動したRunの受付（入口と受付日時。payloadは返さない）"""

    id = serializers.CharField(source="uid", read_only=True)
    binding = serializers.CharField(source="binding.uid", read_only=True)
    binding_name = serializers.CharField(
        source="binding.name", read_only=True, help_text=_("入口の今の名前（名前は版の外で、受付時の名前は残さない）")
    )
    binding_version = serializers.IntegerField(source="binding_revision.number", read_only=True)

    class Meta:
        model = TriggerReceipt
        fields = ["id", "binding", "binding_name", "binding_version", "dedup_key", "scheduled_for", "created"]


class TaskRunDeliveryStateSerializer(ReadOnlyModelSerializer):
    """タスクのRunの配信の状態（実行の履歴の一覧に出す。送った内容と試行の記録は配信の履歴のAPIで返す）"""

    id = serializers.CharField(source="uid", read_only=True)
    event_type = serializers.ChoiceField(choices=NotifyEvent.choices, read_only=True)
    status = serializers.ChoiceField(choices=DeliveryStatus.choices, read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    destination_name = serializers.CharField(source="destination_revision.destination.name", read_only=True)
    destination_extension = serializers.CharField(source="destination_revision.destination.extension", read_only=True)
    destination_is_external = serializers.BooleanField(
        source="destination_revision.destination.is_external", read_only=True
    )

    class Meta:
        model = Delivery
        fields = [
            "id",
            "event_type",
            "status",
            "status_display",
            "destination_name",
            "destination_extension",
            "destination_is_external",
        ]


class TaskRunInputValueSerializer(serializers.Serializer):
    name = serializers.CharField(read_only=True)
    label = serializers.CharField(  # type: ignore[assignment]
        read_only=True, help_text=_("受付時のタスクの版の表示名（その版にない項目は名前）")
    )
    value = serializers.JSONField(read_only=True)


class TaskRunSerializer(RunSerializer):
    """タスクのRun（結果とログを見られる人。authorization.md §7.1）。起動のしかた、受付時のタスクの版と入力、
    配信の状態を足す"""

    task = serializers.CharField(source="task.uid", read_only=True)
    task_name = serializers.SerializerMethodField(help_text=_("受付時のタスクの名前"))
    task_version = serializers.IntegerField(source="task_revision.number", read_only=True)
    launch = serializers.ChoiceField(choices=RunLaunch.choices, read_only=True)
    launch_display = serializers.CharField(source="get_launch_display", read_only=True)
    started_by = serializers.SerializerMethodField(
        help_text=_("手動実行した人かチャットから起動した人（入口からのRunでは空）")
    )
    receipt = serializers.SerializerMethodField(help_text=_("入口からのRunの受付（手動実行では空）"))
    inputs = serializers.SerializerMethodField(
        help_text=_(
            "受け付けた入力の値（型がファイルの項目は /workspace/input の中のパス）。項目の名前のキーの辞書にすると、"
            "APIクライアントのcamelCaseの変換で名前が変わるので、並びにする"
        )
    )
    deliveries_info = TaskRunDeliveryStateSerializer(source="deliveries", many=True, read_only=True)
    can_view_logs = serializers.SerializerMethodField(
        help_text=_(
            "ログ（作業の記録、最初の依頼、配信）も見られるか。偽なら、チャットから起動した人として結果だけを見ている"
            "（作業の計画・使ったSkill・モデル設定・配信・失敗の理由の本文・ステップ数・利用額は空にする。"
            "authorization.md §7.1）"
        )
    )

    can_fix_chat = serializers.SerializerMethodField(
        help_text=_(
            "この実行の入力で修正チャットを始められるか（ログを見られて、今のタスクも管理できる。design.md §11.11）"
        )
    )
    can_rerun = serializers.SerializerMethodField(
        help_text=_(
            "この実行を再実行できるか（終わった本番の実行で、ログを見られて、今のタスクを手動実行できる。"
            "design.md §11.9）"
        )
    )
    source_run = serializers.SerializerMethodField(
        help_text=_("再実行の元の実行のID（再実行でない・元の実行を見られない・一覧では空）")
    )

    class Meta(RunSerializer.Meta):
        fields = [
            *RunSerializer.Meta.fields,
            "task",
            "task_name",
            "task_version",
            "launch",
            "launch_display",
            "started_by",
            "receipt",
            "inputs",
            "deliveries_info",
            "can_view_logs",
            "can_fix_chat",
            "can_rerun",
            "source_run",
        ]
        read_only_fields = fields

    def get_can_view_logs(self, obj: Run) -> bool:
        # 一覧はタスクを管理できる人だけなので、注釈のない一覧では真
        return getattr(obj, "logs_visible", True)

    def get_can_fix_chat(self, obj: Run) -> bool:
        request = self.context.get("request")
        task = obj.task
        if request is None or task is None or obj.kind != RunKind.WORK or not self.get_can_view_logs(obj):
            return False
        return task.current_revision_id is not None and task.can(request.user, TaskAction.MANAGE)

    def get_can_rerun(self, obj: Run) -> bool:
        request = self.context.get("request")
        if request is None or obj.task is None or not self.get_can_view_logs(obj) or rerun_problem(obj):
            return False
        return obj.task.can(request.user, TaskAction.RUN)

    def get_source_run(self, obj: Run) -> str:
        request = self.context.get("request")
        # 一覧では使わないので、行ごとに問い合わせない
        if request is None or getattr(self.context.get("view"), "action", "") == "list":
            return ""
        uid = (((obj.manifest or {}).get("fixed") or {}).get("task") or {}).get("source_run")
        if not uid or obj.launch != RunLaunch.MANUAL or not self.get_can_view_logs(obj):
            return ""
        return uid if Run.objects.visible_to(request.user).filter(uid=uid).exists() else ""

    def to_representation(self, instance: Run) -> dict[str, Any]:
        data = super().to_representation(instance)
        if not data["can_view_logs"]:
            # 起動した人には結果だけを見せる。作業の計画、使ったSkillとモデル設定（タスクの定義）、配信の履歴、失敗の
            # 理由の本文（プロバイダのエラー文等を含みうる）とステップ数・利用額はログとして扱う。終わり方は結果として
            # 出す
            data.update(
                todos=[],
                skills=[],
                deliveries_info=[],
                error="",
                step_count=0,
                model_profile_name="",
                effort="",
                cost=None,
                cost_estimated=False,
                cost_limit=None,
            )
            if data.get("task_info"):
                # 通知の候補と送り先（タスクの定義）も、配信と同じくログとして扱う
                data["task_info"] = {**data["task_info"], "notification": None, "destination_name": ""}
        return data

    def get_task_name(self, obj: Run) -> str:
        # 名前は版の外なので、受付時にManifestへ固定した名前を使う（後で名前を変えても、過去のRunは変えない）
        fixed = ((obj.manifest or {}).get("fixed") or {}).get("task") or {}
        return fixed.get("name") or (obj.task.name if obj.task else "")

    @extend_schema_field(MinimumUserSerializer(allow_null=True))
    def get_started_by(self, obj: Run) -> dict[str, Any] | None:
        # 入口からのRunの実行主体はシステム用のユーザーなので、起動した人として出さない
        if obj.launch not in (RunLaunch.MANUAL, RunLaunch.CHAT):
            return None
        return dict(MinimumUserSerializer(obj.owner).data)

    @extend_schema_field(TaskRunReceiptSerializer(allow_null=True))
    def get_receipt(self, obj: Run) -> dict[str, Any] | None:
        try:
            receipt = obj.trigger_receipt
        except TriggerReceipt.DoesNotExist:
            return None
        return dict(TaskRunReceiptSerializer(receipt).data)

    @extend_schema_field(TaskRunInputValueSerializer(many=True))
    def get_inputs(self, obj: Run) -> list[dict[str, Any]]:
        values = ((obj.manifest or {}).get("fixed") or {}).get("task", {}).get("inputs") or {}
        # Manifest（jsonb）はキーの順を保たないので、受付時のタスクの版の項目の順に並べる
        labels = {i["name"]: i.get("label") or i["name"] for i in obj.task_revision.inputs} if obj.task_revision else {}
        names = [n for n in labels if n in values] + sorted(n for n in values if n not in labels)
        return [{"name": name, "label": labels.get(name, name), "value": values[name]} for name in names]


class HookRunSerializer(serializers.Serializer):
    """Webhookの送り元に返すRunの状態（authorization.md §7.1）。状態と決まった失敗のコードだけで、エラーの本文や
    ログ由来の情報は返さない"""

    run_id = serializers.CharField(source="uid")
    status = serializers.SerializerMethodField(
        help_text=_(
            "waiting_slot・queued・running・waiting_user・waiting_background・retry_wait・cancelling・completed・failed・"
            "cancelled"
        )
    )
    failure_code = serializers.SerializerMethodField(help_text=_("失敗・停止したときの終わり方（例：step_limit）"))

    def get_status(self, obj: Run) -> str:
        return RunStatus(obj.status).name.lower()

    def get_failure_code(self, obj: Run) -> str | None:
        if obj.status in (RunStatus.FAILED, RunStatus.CANCELLED) and obj.end_reason is not None:
            return RunEndReason(obj.end_reason).name.lower()
        return None


class HookReceivedSerializer(HookRunSerializer):
    run_id = serializers.CharField(
        source="uid", allow_null=True, help_text=_("前に受け付けた要求の実行を削除していれば空（状態は deleted）")
    )
    status = serializers.SerializerMethodField(
        help_text=_(
            "waiting_slot・queued・running・waiting_user・waiting_background・retry_wait・cancelling・completed・failed・"
            "cancelled・deleted"
            "（deleted は前に受け付けた要求の実行を削除した）"
        )
    )
    duplicate = serializers.BooleanField(help_text=_("前に受け付けた要求の再送（新しいRunは作っていない）"))


class HookErrorSerializer(serializers.Serializer):
    code = serializers.CharField(help_text=_("決まった誤りのコード（例：invalid_inputs）"))
    detail = serializers.CharField()
    inputs = serializers.DictField(
        child=serializers.CharField(), required=False, help_text=_("入力の項目ごとの誤り（invalid_inputs のとき）")
    )
