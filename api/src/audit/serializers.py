from datetime import UTC, datetime

from auditlog.models import LogEntry
from django.core.exceptions import FieldDoesNotExist
from django.db import models
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from user.serializers import MinimumUserSerializer
from utils.serializers import ReadOnlyModelSerializer

ACTIONS = {
    LogEntry.Action.CREATE: "create",
    LogEntry.Action.UPDATE: "update",
    LogEntry.Action.DELETE: "delete",
    LogEntry.Action.ACCESS: "access",
}
# OpenAPIの名前（AuditLogActionEnum）を付けるために、選択肢を取り出しておく（settings の ENUM_NAME_OVERRIDES）
ACTION_CHOICES = list(ACTIONS.values())


def content_type_key(content_type) -> str:
    return f"{content_type.app_label}.{content_type.model}"


def content_type_label(content_type) -> str:
    """Modelの表示名（Modelがなくなっていれば、ContentTypeに残った名前）"""
    model = content_type.model_class()
    return str(model._meta.verbose_name) if model else content_type.name


class AuditLogChangeSerializer(serializers.Serializer):
    field = serializers.CharField(help_text="列の名前")
    verbose_name = serializers.CharField(help_text="列の表示名")
    old = serializers.CharField(allow_null=True, help_text="前の値（多対多の変更では空）")
    new = serializers.CharField(allow_null=True, help_text="後の値（多対多の変更では空）")
    operation = serializers.ChoiceField(
        choices=["add", "remove", "clear"], allow_null=True, help_text="多対多の変更の操作（ほかの列では空）"
    )
    objects = serializers.ListField(child=serializers.CharField(), help_text="多対多の変更で足した・外したもの")


def _display(value, field, choices: dict[str, str]) -> str | None:
    # auditlogは値を文字列にして残す（空は "None"。日時はUTCのまま）
    if value is None or value == "None":
        return None
    text = str(value)
    if isinstance(field, models.DateTimeField):
        try:
            when = datetime.fromisoformat(text)
        except ValueError:
            return text
        if timezone.is_naive(when):
            when = timezone.make_aware(when, UTC)
        return timezone.localtime(when).strftime("%Y-%m-%d %H:%M:%S")
    return str(choices.get(text, text))


def format_changes(entry: LogEntry) -> list[dict]:
    """変わった列を「前 → 後」の形にする。外部キーは記録に残ったIDのまま出す（行ごとに対象を引かない。
    消えていることもある）"""
    model = entry.content_type.model_class()
    result = []
    for name, value in (entry.changes_dict or {}).items():
        field = None
        if model is not None:
            try:
                field = model._meta.get_field(name)
            except FieldDoesNotExist:
                field = None
        # 逆向きの関連（作成の記録に「run.Run.None」の形で残る）は、その行の値ではないので出さない
        if field is not None and not field.concrete and not field.many_to_many:
            continue
        label = str(getattr(field, "verbose_name", "") or name)
        choices = {str(k): v for k, v in (getattr(field, "choices", None) or [])}
        if isinstance(value, dict) and value.get("type") == "m2m":
            result.append(
                {
                    "field": name,
                    "verbose_name": label,
                    "old": None,
                    "new": None,
                    "operation": value.get("operation"),
                    "objects": [str(o) for o in value.get("objects", [])],
                }
            )
            continue
        old, new = [*value, None, None][:2] if isinstance(value, list | tuple) else (None, value)
        result.append(
            {
                "field": name,
                "verbose_name": label,
                "old": _display(old, field, choices),
                "new": _display(new, field, choices),
                "operation": None,
                "objects": [],
            }
        )
    return result


class AuditLogSerializer(ReadOnlyModelSerializer):
    """監査ログの1件（`auditlog.view_logentry` を持つ人。design.md §8）"""

    id = serializers.CharField(source="pk", read_only=True)
    action = serializers.SerializerMethodField(help_text="操作の種類")
    content_type = serializers.SerializerMethodField(help_text="対象の種類（`<app_label>.<model>`）")
    content_type_name = serializers.SerializerMethodField(help_text="対象の種類の表示名")
    actor = MinimumUserSerializer(
        read_only=True, allow_null=True, help_text="操作した人（いなければ空。システムの処理）"
    )
    changes = serializers.SerializerMethodField(help_text="変わった列")

    class Meta:
        model = LogEntry
        fields = [
            "id",
            "timestamp",
            "action",
            "content_type",
            "content_type_name",
            "object_pk",
            "object_repr",
            "actor",
            "actor_email",
            "remote_addr",
            "changes",
        ]

    @extend_schema_field(serializers.ChoiceField(choices=ACTION_CHOICES))
    def get_action(self, obj: LogEntry) -> str:
        return ACTIONS.get(obj.action, "update")

    def get_content_type(self, obj: LogEntry) -> str:
        return content_type_key(obj.content_type)

    def get_content_type_name(self, obj: LogEntry) -> str:
        return content_type_label(obj.content_type)

    @extend_schema_field(AuditLogChangeSerializer(many=True))
    def get_changes(self, obj: LogEntry) -> list[dict]:
        return format_changes(obj)


class AuditLogContentTypeSerializer(serializers.Serializer):
    value = serializers.CharField(help_text="`<app_label>.<model>`（一覧の絞り込みの content_type に渡す）")
    name = serializers.CharField(help_text="表示名")
