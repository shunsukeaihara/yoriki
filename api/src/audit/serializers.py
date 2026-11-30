from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime

from auditlog.models import LogEntry
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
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
    # auditlogは多対多の変更を add と delete で残す（全部外したときも delete）
    operation = serializers.ChoiceField(
        choices=["add", "delete"], allow_null=True, help_text="多対多の変更の操作（ほかの列では空）"
    )
    objects = serializers.ListField(child=serializers.CharField(), help_text="多対多の変更で足した・外したもの")


# 外部キーの値（参照先のModelと記録に残った値）→ 今の表示名
RelatedNames = dict[tuple[type[models.Model], str], str]


def _model_field(model, name: str):
    if model is None:
        return None
    try:
        return model._meta.get_field(name)
    except FieldDoesNotExist:
        return None


def _is_foreign_key(field) -> bool:
    return field is not None and field.concrete and (field.many_to_one or field.one_to_one)


def related_names(entries: Iterable[LogEntry]) -> RelatedNames:
    """変わった列の外部キーの今の表示名を、参照先のModelごとにまとめて引く（行ごとに引かない）。
    参照先が消えていれば入れない（IDだけを出す）"""
    values: dict[tuple[type[models.Model], str], set[str]] = defaultdict(set)
    for entry in entries:
        model = entry.content_type.model_class()
        for name, value in (entry.changes_dict or {}).items():
            field = _model_field(model, name)
            if not _is_foreign_key(field) or not isinstance(value, list | tuple):
                continue
            target = field.target_field
            for v in value:
                if v is None or v == "None":
                    continue
                try:
                    target.to_python(v)
                except ValidationError:
                    continue
                values[(field.related_model, target.attname)].add(str(v))
    names: RelatedNames = {}
    for (related, attname), keys in values.items():
        # __str__ が1段目の外部キーを使うもの（「接続 v3」の形）のために、それも一緒に引く
        joins = [f.name for f in related._meta.concrete_fields if f.many_to_one or f.one_to_one]
        queryset = related._base_manager.filter(**{f"{attname}__in": keys})
        for obj in queryset.select_related(*joins) if joins else queryset:
            names[(related, str(getattr(obj, attname)))] = str(obj)
    return names


def _display(value, field, choices: dict[str, str], names: RelatedNames) -> str | None:
    # auditlogは値を文字列にして残す（空は "None"。日時はUTCのまま。外部キーは参照先のID）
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
    if isinstance(field, models.BooleanField) and text in ("True", "False"):
        return str(_("はい") if text == "True" else _("いいえ"))
    if _is_foreign_key(field):
        name = names.get((field.related_model, text))
        return f"{name}（{text}）" if name is not None else text
    return str(choices.get(text, text))


def format_changes(entry: LogEntry, names: RelatedNames | None = None) -> list[dict]:
    """変わった列を「前 → 後」の形にする。外部キーは「今の表示名（ID）」にする（参照先が消えていればIDだけ）。
    names は related_names で、一覧ではページの分をまとめて引いて渡す"""
    model = entry.content_type.model_class()
    if names is None:
        names = related_names([entry])
    result = []
    for name, value in (entry.changes_dict or {}).items():
        field = _model_field(model, name)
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
                "old": _display(old, field, choices, names),
                "new": _display(new, field, choices, names),
                "operation": None,
                "objects": [],
            }
        )
    return result


class AuditLogListSerializer(serializers.ListSerializer):
    """外部キーの表示名を、ページの分をまとめて引いてから1件ずつにする"""

    def to_representation(self, data):
        entries = list(data.all() if isinstance(data, models.manager.BaseManager) else data)
        assert isinstance(self.child, AuditLogSerializer)
        self.child.related_names = related_names(entries)
        return super().to_representation(entries)


class AuditLogSerializer(ReadOnlyModelSerializer):
    """監査ログの1件（`auditlog.view_logentry` を持つ人。design.md §8）"""

    related_names: RelatedNames | None = None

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
        list_serializer_class = AuditLogListSerializer

    @extend_schema_field(serializers.ChoiceField(choices=ACTION_CHOICES))
    def get_action(self, obj: LogEntry) -> str:
        return ACTIONS.get(obj.action, "update")

    def get_content_type(self, obj: LogEntry) -> str:
        return content_type_key(obj.content_type)

    def get_content_type_name(self, obj: LogEntry) -> str:
        return content_type_label(obj.content_type)

    @extend_schema_field(AuditLogChangeSerializer(many=True))
    def get_changes(self, obj: LogEntry) -> list[dict]:
        return format_changes(obj, self.related_names)


class AuditLogContentTypeSerializer(serializers.Serializer):
    value = serializers.CharField(help_text="`<app_label>.<model>`（一覧の絞り込みの content_type に渡す）")
    name = serializers.CharField(help_text="表示名")
