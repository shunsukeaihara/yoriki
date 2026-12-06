from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from artifact.models import Artifact, ArtifactKind
from artifact.serializers import ArtifactSerializer
from connector.models import Connector
from harness.connectors import MAX_EXPLICIT_CONNECTORS
from harness.skills import MAX_EXPLICIT_SKILLS
from llm.models import ModelProfile
from llm.serializers import AppModelProfileSerializer
from run.models import ACTIVE_STATUSES, Run, RunEndReason, RunStatus, RunTrigger
from run.serializers import RunSerializer
from skill.models import Skill, SkillAction
from usage import budget as budgets
from user.models import Department
from user.serializers import MinimumDepartmentSerializer
from utils.fields import NormalizedTextField

from .dispatch import CannotStart, post_message
from .models import Conversation, ConversationMessage, InstructionKind, InstructionState, MessageRole


class ConversationTaskSerializer(serializers.Serializer):
    """修正チャットで直すタスク（今の名前と範囲。design.md §11.11）"""

    id = serializers.CharField(source="uid", read_only=True)
    name = serializers.CharField(read_only=True)
    scope = serializers.IntegerField(read_only=True)
    scope_display = serializers.CharField(source="get_scope_display", read_only=True)
    deleted = serializers.BooleanField(read_only=True)


class ConversationSerializer(serializers.ModelSerializer):
    """自分の会話。モデル設定を省くと既定のモデル設定にする。実行中に変えると、次のステップから切り替わる"""

    id = serializers.CharField(source="uid", read_only=True)
    model_profile: "serializers.SlugRelatedField[Any]" = serializers.SlugRelatedField(
        slug_field="uid",
        queryset=ModelProfile.objects.filter(
            deleted=False, is_active=True, current_version__connection__is_active=True
        ).select_related("current_version__connection"),
        required=False,
    )
    model_profile_info = AppModelProfileSerializer(source="model_profile", read_only=True)
    effort = serializers.CharField(
        max_length=50, required=False, allow_blank=True, help_text=_("空ならモデルの既定。値を入れると固定する")
    )
    active_run = serializers.SerializerMethodField()
    task = ConversationTaskSerializer(
        read_only=True, allow_null=True, help_text=_("修正チャットで直すタスク（ふつうの会話では空）")
    )
    budget_department: "serializers.SlugRelatedField[Any]" = serializers.SlugRelatedField(
        slug_field="uid",
        queryset=Department.objects.active(),
        required=False,
        allow_null=True,
        help_text=_(
            "予算を計上する部門（所属している部門から選ぶ。作成で省くと、所属が1つならその部門。空で所属がなければ"
            "システムの枠。修正チャットではタスクの計上先を使う。design.md §9.1）"
        ),
    )
    budget_department_info = MinimumDepartmentSerializer(source="budget_department", read_only=True, allow_null=True)

    class Meta:
        model = Conversation
        fields = [
            "id",
            "model_profile",
            "model_profile_info",
            "effort",
            "handles_sensitive_data",
            "title",
            "last_posted",
            "archived",
            "active_run",
            "task",
            "budget_department",
            "budget_department_info",
            "created",
            "updated",
        ]
        read_only_fields = ["last_posted", "archived", "created", "updated"]

    def get_fields(self):
        fields = super().get_fields()
        return fields

    @extend_schema_field(RunSerializer(allow_null=True))
    def get_active_run(self, obj: Conversation) -> dict[str, Any] | None:
        run = obj.runs.filter(status__in=ACTIVE_STATUSES).select_related("model_version__profile").first()
        if run is None:
            return None
        request = self.context.get("request")
        if run.trigger == RunTrigger.TASK and (
            request is None or not Run.objects.visible_to(request.user).filter(pk=run.pk).exists()
        ):
            # 修正チャットの持ち主がタスクを管理できなくなったら、タスクのRunは見せない（authorization.md §7.1）。
            # その間は送れず（post_message() が断る）、Runも次の区切りで止まる
            return None
        return RunSerializer(run, context=self.context).data

    def validate_title(self, value: str) -> str:
        # 1行で持つ（改行は空白にする）。空のタイトルは最初の発言から付けるので、付いた後に空へは戻さない
        value = " ".join(value.splitlines()).strip()
        if self.instance is not None and not value:
            raise serializers.ValidationError(_("タイトルを入力してください"))
        return value

    def validate(self, attrs):
        profile = attrs.get("model_profile") or getattr(self.instance, "model_profile", None)
        if profile is None:
            profile = ModelProfile.objects.filter(deleted=False, is_active=True, is_default=True).first()
            if profile is None:
                raise serializers.ValidationError({"model_profile": _("モデル設定を選んでください")})
            attrs["model_profile"] = profile
        sensitive = attrs.get("handles_sensitive_data", getattr(self.instance, "handles_sensitive_data", False))
        if (
            self.instance is not None
            and self.instance.is_task_fix
            and sensitive != self.instance.handles_sensitive_data
        ):
            # 修正チャットの機密の区分は、始めたときのタスクの版で決まる（タスクのRunはタスクのモデルで動くので、会話を
            # 機密にしてもローカルLLMにならない。design.md §11.11）
            raise serializers.ValidationError(
                {"handles_sensitive_data": _("修正チャットの機密の区分は変えられません。タスクの設定で変えてください")}
            )
        if self.instance is not None and self.instance.handles_sensitive_data and not sensitive:
            raise serializers.ValidationError(
                {"handles_sensitive_data": _("個人情報・機密情報を扱う会話は、扱わない会話に戻せません")}
            )
        version = profile.current_version
        if version is None:
            raise serializers.ValidationError({"model_profile": _("このモデル設定は使えません")})
        if sensitive and not version.is_local:
            raise serializers.ValidationError(
                {"model_profile": _("個人情報や機密情報を扱う会話では、ローカルLLMのモデルを選んでください")}
            )
        if self.instance is not None and self.instance.is_task_fix and not version.supports_tools:
            # 修正チャットのモデルはタスクの編集のRunで使い、タスク管理のToolが要る（実行中の編集のRunも切り替わる）
            raise serializers.ValidationError(
                {"model_profile": _("修正チャットでは、Toolを使えるモデルを選んでください")}
            )
        self._validate_budget_department(attrs)
        effort = attrs.get("effort", getattr(self.instance, "effort", ""))
        if "model_profile" in attrs and "effort" not in attrs:
            effort = attrs["effort"] = ""  # モデルを変えたら、そのモデルの既定から始める
        if effort and effort not in version.effort_values:
            raise serializers.ValidationError({"effort": _("このモデルが受け付けるeffortの値から選んでください")})
        return attrs

    def _validate_budget_department(self, attrs) -> None:
        owner = self.instance.owner if self.instance is not None else self.context["request"].user
        if "budget_department" not in attrs:
            if self.instance is None:
                attrs["budget_department"] = budgets.default_department(owner)
            return
        department = attrs["budget_department"]
        if department is None:
            return
        if self.instance is not None and self.instance.is_task_fix:
            raise serializers.ValidationError(
                {"budget_department": _("修正チャットの予算は、タスクの計上先に入ります")}
            )
        if not Department.objects.joined_by(owner).filter(pk=department.pk).exists():
            raise serializers.ValidationError({"budget_department": _("所属している部門を選んでください")})

    def update(self, instance: Conversation, validated_data) -> Conversation:
        actor = validated_data.pop("actor", None)
        with transaction.atomic():
            # 機密にした会話は戻せない。同時に別の更新が機密にしていれば、古い値で上書きせず、クラウドのモデルへ
            # 変えさせない（会話の行をロックして読み直す）
            locked = Conversation.objects.select_for_update().get(pk=instance.pk)
            if locked.handles_sensitive_data:
                if not validated_data.get("handles_sensitive_data", True):
                    raise serializers.ValidationError(
                        {"handles_sensitive_data": _("個人情報・機密情報を扱う会話は、扱わない会話に戻せません")}
                    )
                validated_data["handles_sensitive_data"] = True
            if validated_data.get("handles_sensitive_data", locked.handles_sensitive_data):
                # 保存した後のモデル（別の更新が変えていれば、そのモデル）がローカルLLMか確かめる
                profile = validated_data.get("model_profile") or locked.model_profile
                if profile.current_version is None or not profile.current_version.is_local:
                    raise serializers.ValidationError(
                        {"model_profile": _("個人情報や機密情報を扱う会話では、ローカルLLMのモデルを選んでください")}
                    )
            effort = validated_data.get("effort", "")
            current = locked.model_profile.current_version
            # 検証の後に別の更新がモデルを変えていれば、そのモデルの値か確かめ直す
            if "model_profile" not in validated_data and effort and current and effort not in current.effort_values:
                raise serializers.ValidationError({"effort": _("このモデルが受け付けるeffortの値から選んでください")})
            becomes_sensitive = (
                validated_data.get("handles_sensitive_data", False) and not locked.handles_sensitive_data
            )
            # 読み直した会話を更新する（検証の前に読んだ古い値、例えば機密にする前のクラウドのモデルを書き戻さない）
            instance = super().update(locked, validated_data)
            # 機密にするときは、実行中のRunが別のモデル（モデル設定の前の版等）を使っていても、会話のモデル
            # （ローカルLLM）に切り替える
            if "model_profile" in validated_data or "effort" in validated_data or becomes_sensitive:
                self._switch_active_run(instance, actor)
            if becomes_sensitive:
                # 実行中のRunも、モデルの切り替えの候補をローカルLLMだけにする。機密のConnector・Skillの一覧は
                # Run開始時に決めるので、次の依頼から出る
                Run.objects.filter(conversation=instance, status__in=ACTIVE_STATUSES).exclude(
                    trigger=RunTrigger.TASK
                ).update(handles_sensitive_data=True)
        return instance

    @staticmethod
    def _switch_active_run(conversation: Conversation, actor) -> None:
        """実行中のRunにも、利用者の明示した切り替えとして反映する（design.md §4.8）"""
        from .dispatch import resolve_effort  # noqa: PLC0415  ここでだけ使う

        run = (
            Run.objects.select_for_update()
            .filter(conversation=conversation, status__in=ACTIVE_STATUSES)
            .exclude(trigger=RunTrigger.TASK)  # 修正チャットのタスクのRunは、タスクのモデル設定のまま動かす
            .first()
        )
        if run is None:
            return
        version = conversation.model_profile.current_version
        if version is None:
            return
        effort = resolve_effort(conversation, version)
        if run.model_version_id != version.pk or run.effort != effort:
            run.switch_model(version, effort, actor=actor, trigger="user")


class InstructionInfoSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=InstructionKind.choices, read_only=True)
    state = serializers.ChoiceField(choices=InstructionState.choices, read_only=True)
    state_display = serializers.CharField(source="get_state_display", read_only=True)


class MessageSkillSerializer(serializers.Serializer):
    """メッセージで指定したSkill（送ったときの名前）"""

    id = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)


class MessageConnectorSerializer(serializers.Serializer):
    """メッセージで指定したConnector（送ったときの名前）"""

    id = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)


class MessageSkillEditSerializer(serializers.Serializer):
    """メッセージのSkillの編集の依頼（送ったときの名前）。新しいSkillを作る依頼ではidが空"""

    id = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)


class LaunchedTaskRunSerializer(serializers.ModelSerializer):
    """チャットから起動したタスクのRun（会話のカード）。起動した人が見られる結果だけ（authorization.md §7.1。失敗の
    理由の本文はログとして扱い、終わり方だけを出す）"""

    id = serializers.CharField(source="uid", read_only=True)
    task = serializers.CharField(source="task.uid", read_only=True)
    task_name = serializers.SerializerMethodField(help_text=_("受付時のタスクの名前"))
    status = serializers.ChoiceField(choices=RunStatus.choices, read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    end_reason = serializers.ChoiceField(choices=RunEndReason.choices, read_only=True, allow_null=True)
    end_reason_display = serializers.CharField(source="get_end_reason_display", read_only=True, allow_null=True)
    response = serializers.SerializerMethodField(
        help_text=_("エージェントの最後の応答（終わるまでは空。削除したら空）")
    )
    deleted = serializers.BooleanField(
        source="conversation.deleted", read_only=True, help_text=_("実行が削除された（応答は出さない。design.md §8）")
    )

    class Meta:
        model = Run
        fields = [
            "id",
            "task",
            "task_name",
            "deleted",
            "status",
            "status_display",
            "end_reason",
            "end_reason_display",
            "response",
            "created",
            "finished",
        ]
        read_only_fields = fields

    def get_task_name(self, obj: Run) -> str:
        fixed = ((obj.manifest or {}).get("fixed") or {}).get("task") or {}
        return fixed.get("name") or (obj.task.name if obj.task else "")

    def get_response(self, obj: Run) -> str:
        if obj.conversation.deleted:
            return ""
        # このRunの応答（修正チャットのように、1つの会話に複数のRunがあっても混ざらないように）
        message = obj.messages.filter(role=MessageRole.AGENT).order_by("-pk").first()
        return message.body if message else ""


class MessageSerializer(serializers.ModelSerializer):
    """会話のメッセージ。投稿すると、新しい依頼・今の作業への追加指示・確認への回答・次の依頼のどれかになる"""

    id = serializers.CharField(source="uid", read_only=True)
    run: "serializers.SlugRelatedField[Any]" = serializers.SlugRelatedField(
        slug_field="uid", read_only=True, allow_null=True
    )
    # 外部スレッドからの投稿とエージェントの応答では空
    sender: "serializers.SlugRelatedField[Any]" = serializers.SlugRelatedField(
        slug_field="uid", read_only=True, allow_null=True
    )
    role = serializers.ChoiceField(choices=MessageRole.choices, read_only=True)
    body = NormalizedTextField(max_length=20000, allow_blank=True, required=False, default="")
    attachments: "serializers.SlugRelatedField[Artifact]" = serializers.SlugRelatedField(
        slug_field="uid",
        many=True,
        required=False,
        queryset=Artifact.objects.none(),
        help_text=_("送る添付（この会話にアップロードして、まだ送っていないもの）"),
    )
    attachments_info = ArtifactSerializer(source="attachments", many=True, read_only=True)
    skills: "serializers.SlugRelatedField[Skill]" = serializers.SlugRelatedField(
        slug_field="uid",
        many=True,
        required=False,
        queryset=Skill.objects.none(),
        write_only=True,
        help_text=_("入力欄の `/` で指定したSkill。実行中なら次の依頼になる（Skillの版は依頼を始めるときに決める）"),
    )
    skills_info = MessageSkillSerializer(source="skills", many=True, read_only=True)
    connectors: "serializers.SlugRelatedField[Connector]" = serializers.SlugRelatedField(
        slug_field="uid",
        many=True,
        required=False,
        queryset=Connector.objects.none(),
        write_only=True,
        help_text=_(
            "入力欄の `@` で指定したConnector。実行中なら次の依頼になる（使える一覧は依頼を始めるときに決める）"
        ),
    )
    connectors_info = MessageConnectorSerializer(source="connectors", many=True, read_only=True)
    edit_skill: "serializers.SlugRelatedField[Skill]" = serializers.SlugRelatedField(
        slug_field="uid",
        required=False,
        allow_null=True,
        queryset=Skill.objects.none(),
        write_only=True,
        help_text=_("入力欄の `/` で「編集」を選んだSkill。このメッセージはSkillの編集の依頼になる（別のRunで行う）"),
    )
    create_skill = serializers.BooleanField(
        required=False,
        default=False,
        write_only=True,
        help_text=_("入力欄の `/` で「新しいSkillを作る」を選んだ。このメッセージは新しいSkillを作る依頼になる"),
    )
    skill_edit = serializers.SerializerMethodField()
    client_message_id = serializers.CharField(max_length=64, required=False, allow_blank=True, write_only=True)
    instruction = InstructionInfoSerializer(read_only=True, allow_null=True)
    task_run = LaunchedTaskRunSerializer(
        read_only=True, allow_null=True, help_text=_("チャットから起動したタスクのRun（カードとして出すメッセージ）")
    )

    class Meta:
        model = ConversationMessage
        fields = [
            "id",
            "run",
            "sender",
            "role",
            "body",
            "attachments",
            "attachments_info",
            "skills",
            "skills_info",
            "connectors",
            "connectors_info",
            "edit_skill",
            "create_skill",
            "skill_edit",
            "client_message_id",
            "instruction",
            "task_run",
            "is_partial",
            "created",
        ]
        read_only_fields = ["is_partial", "created"]

    def get_fields(self):
        fields = super().get_fields()
        # 添付に指定できるのは、ログインユーザーがこの会話にアップロードしたファイルだけ。送信済みのものも受け付け、
        # 同じ client_message_id の再送なら post_message() が前のメッセージを返し、別のメッセージなら断る
        request, view = self.context.get("request"), self.context.get("view")
        attachments = fields["attachments"]
        # スキーマの生成（swagger_fake_view）では、URLの会話がないので絞り込まない（選べるものはない）
        if (
            request is not None
            and view is not None
            and not getattr(view, "swagger_fake_view", False)
            and isinstance(attachments, serializers.ManyRelatedField)
        ):
            relation: Any = attachments.child_relation
            relation.queryset = Artifact.objects.owned_by(request.user).filter(
                conversation=view.conversation, kind=ArtifactKind.ATTACHMENT
            )
        skills = fields["skills"]
        if request is not None and isinstance(skills, serializers.ManyRelatedField):
            # 指定できるのは、利用者が使えるSkillだけ（使えるかはRun開始時にもう一度確かめる）
            skill_relation: Any = skills.child_relation
            skill_relation.queryset = Skill.objects.usable_by(request.user)
        connectors = fields["connectors"]
        if request is not None and isinstance(connectors, serializers.ManyRelatedField):
            # 指定できるのは、利用者が使えるConnectorだけ（使えるか、機密ならモデルがローカルLLMかは、Run開始時に
            # もう一度確かめる）
            connector_relation: Any = connectors.child_relation
            connector_relation.queryset = Connector.objects.usable_by(request.user, personal=True)
        edit_skill: Any = fields["edit_skill"]
        if request is not None:
            # 編集の権限は validate_edit_skill() で確かめる（見えないSkillは、ないものとして断る）
            edit_skill.queryset = Skill.objects.visible_to(request.user).in_conversation()
        return fields

    @extend_schema_field(MessageSkillEditSerializer(allow_null=True))
    def get_skill_edit(self, obj: ConversationMessage) -> dict[str, str] | None:
        return obj.skill_edit or None

    def to_representation(self, instance):
        data = super().to_representation(instance)
        if not hasattr(instance, "instruction"):
            data["instruction"] = None
        if instance.task_run_id is None and (purged := instance.purged_task_run):
            # 物理削除した実行のカード。論理削除と同じく、削除されたことだけを出す（design.md §8）
            status = RunStatus(purged["status"])
            data["task_run"] = {
                "id": "",
                "task": purged.get("task", ""),
                "task_name": purged.get("task_name", ""),
                "deleted": True,
                "status": status.value,
                "status_display": str(status.label),
                "end_reason": None,
                "end_reason_display": None,
                "response": "",
                "created": purged.get("created"),
                "finished": purged.get("finished"),
            }
        return data

    def validate_attachments(self, value: list[Artifact]) -> list[Artifact]:
        limit = settings.YORIKI_ATTACHMENTS_PER_MESSAGE
        if len(value) > limit:
            raise serializers.ValidationError(_("添付は%(limit)s個までです") % {"limit": limit})
        return list(dict.fromkeys(value))

    def validate_skills(self, value: list[Skill]) -> list[Skill]:
        value = list(dict.fromkeys(value))
        if len(value) > MAX_EXPLICIT_SKILLS:
            raise serializers.ValidationError(_("Skillは%(limit)s個まで指定できます") % {"limit": MAX_EXPLICIT_SKILLS})
        return value

    def validate_connectors(self, value: list[Connector]) -> list[Connector]:
        value = list(dict.fromkeys(value))
        if len(value) > MAX_EXPLICIT_CONNECTORS:
            raise serializers.ValidationError(
                _("Connectorは%(limit)s個まで指定できます") % {"limit": MAX_EXPLICIT_CONNECTORS}
            )
        return value

    def validate_edit_skill(self, value: Skill | None) -> Skill | None:
        if value is not None and not value.can(self.context["request"].user, SkillAction.EDIT):
            raise serializers.ValidationError(_("このSkillを編集する権限がありません"))
        return value

    def validate(self, attrs):
        editing = attrs.get("edit_skill") is not None or attrs.get("create_skill")
        if editing and attrs.get("skills"):
            raise serializers.ValidationError(
                {"skills": _("Skillの編集の依頼では、使うSkillを指定できません。別のメッセージで送ってください")}
            )
        if attrs.get("edit_skill") is not None and attrs.get("create_skill"):
            raise serializers.ValidationError(
                {"create_skill": _("編集と新しいSkillの作成は、どちらか1つにしてください")}
            )
        if editing and not attrs.get("body", "").strip():
            raise serializers.ValidationError({"body": _("Skillをどう変えるかを入力してください")})
        if not attrs.get("body", "").strip() and not attrs.get("attachments") and not attrs.get("skills"):
            raise serializers.ValidationError({"body": _("本文を入力してください")})
        return attrs

    @staticmethod
    def _skill_edit(validated_data) -> dict[str, str] | None:
        if (skill := validated_data.get("edit_skill")) is not None:
            return {"id": skill.uid, "name": skill.name}
        if validated_data.get("create_skill"):
            return {"id": "", "name": ""}
        return None

    def create(self, validated_data) -> ConversationMessage:
        try:
            return post_message(
                validated_data["conversation"],
                body=validated_data["body"],
                client_message_id=validated_data.get("client_message_id", ""),
                actor=validated_data["sender"],
                attachments=validated_data.get("attachments", []),
                skills=validated_data.get("skills", []),
                connectors=validated_data.get("connectors", []),
                skill_edit=self._skill_edit(validated_data),
            )
        except CannotStart as exc:
            raise serializers.ValidationError({"non_field_errors": [str(exc)]}) from exc
