from datetime import datetime, time, timedelta

from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.contrib.contenttypes.models import ContentType
from django.http import StreamingHttpResponse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import mixins
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from user.models import User
from user.serializers import MinimumUserSerializer
from utils.permissions import require_permission

from . import csv_export
from .serializers import (
    ACTIONS,
    AuditLogContentTypeSerializer,
    AuditLogSerializer,
    content_type_key,
    content_type_label,
)

SYSTEM_ACTOR = "system"
# 絞り込みで選べる操作の種類（参照の記録は作らないので選ばせない）
FILTER_ACTIONS = {name: value for value, name in ACTIONS.items() if value != LogEntry.Action.ACCESS}


def _start_of(day) -> datetime:
    """基盤のタイムゾーン（既定は日本時間）での、その日の0時"""
    return timezone.make_aware(datetime.combine(day, time.min))


class AuditLogFilter(filters.FilterSet):
    content_type = filters.CharFilter(label=_("対象の種類（<app_label>.<model>）"), method="filter_content_type")
    object_pk = filters.CharFilter(label=_("対象のID（記録に残ったIDと完全に一致）"))
    action = filters.ChoiceFilter(
        label=_("操作の種類"), choices=[(name, name) for name in FILTER_ACTIONS], method="filter_action"
    )
    actor = filters.CharFilter(
        label=_("操作した人（ユーザーのID。system は操作した人のない記録）"), method="filter_actor"
    )
    timestamp_from = filters.DateFilter(label=_("この日から（その日を含む）"), method="filter_from")
    timestamp_to = filters.DateFilter(label=_("この日まで（その日を含む）"), method="filter_to")

    class Meta:
        model = LogEntry
        fields = ["content_type", "object_pk", "action", "actor", "timestamp_from", "timestamp_to"]

    def filter_content_type(self, queryset, name, value):
        app_label, _sep, model = value.partition(".")
        return queryset.filter(content_type__app_label=app_label, content_type__model=model)

    def filter_action(self, queryset, name, value):
        return queryset.filter(action=FILTER_ACTIONS[value])

    def filter_actor(self, queryset, name, value):
        if value == SYSTEM_ACTOR:
            return queryset.filter(actor__isnull=True)
        return queryset.filter(actor__uid=value)

    def filter_from(self, queryset, name, value):
        # 日付の比較（__date）にすると索引を使えないので、その日の0時からの範囲にする
        return queryset.filter(timestamp__gte=_start_of(value))

    def filter_to(self, queryset, name, value):
        return queryset.filter(timestamp__lt=_start_of(value + timedelta(days=1)))


@extend_schema(
    description="監査ログ（django-auditlogの記録）の一覧（見るだけ。所属・持ち主で絞らず全件。design.md §8、"
    "authorization.md §7.3）",
    tags=["manage/audit_log"],
)
class AuditLogViewSet(mixins.ListModelMixin, GenericViewSet):
    # view だけで判定する（LogEntryを変える操作は持たない）
    permission_classes = [require_permission("auditlog.view_logentry")]
    queryset = LogEntry.objects.select_related("content_type", "actor")
    serializer_class = AuditLogSerializer
    filterset_class = AuditLogFilter
    ordering = ("-timestamp", "-pk")
    # 一覧では文字列で探さない（actors の選択肢だけが上書きする）
    search_fields: tuple[str, ...] = ()

    @extend_schema(
        description="絞り込みの対象の種類の選択肢（auditlogに登録したModel。表示名の順）",
        responses=AuditLogContentTypeSerializer(many=True),
    )
    @action(detail=False, methods=["get"], pagination_class=None, filterset_class=None)
    def content_types(self, request):
        types = ContentType.objects.get_for_models(*auditlog.get_models()).values()
        items = sorted(
            ({"value": content_type_key(t), "name": content_type_label(t)} for t in types),
            key=lambda i: (i["name"], i["value"]),
        )
        return Response(AuditLogContentTypeSerializer(items, many=True).data)

    @extend_schema(
        description="絞り込みの操作した人の選択肢（無効にしたユーザーも含むすべて。メールアドレス・表示名で検索）",
        responses=MinimumUserSerializer(many=True),
    )
    @action(
        detail=False,
        methods=["get"],
        queryset=User.objects.all(),
        serializer_class=MinimumUserSerializer,
        filterset_class=None,
        search_fields=("email", "display_name"),
        ordering=("email", "pk"),
    )
    def actors(self, request):
        page = self.paginate_queryset(self.filter_queryset(self.get_queryset()))
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @extend_schema(
        description="一覧と同じ絞り込みの結果を、新しい順にCSV（UTF-8、BOM付き）で書き出す。1件を1行にし、"
        f"変わった列は1つのセルに入れる。{csv_export.EXPORT_LIMIT}件を超えるときは400（design.md §8）",
        responses={
            (200, "text/csv"): OpenApiResponse(OpenApiTypes.STR, description="CSV"),
            400: OpenApiResponse(description="件数が上限を超える"),
        },
    )
    @action(detail=False, methods=["get"], pagination_class=None)
    def export(self, request):
        queryset = self.filter_queryset(self.get_queryset())
        if queryset.count() > csv_export.EXPORT_LIMIT:
            raise ValidationError(
                _("書き出せるのは{limit}件までです。期間などで絞ってください").format(
                    limit=f"{csv_export.EXPORT_LIMIT:,}"
                )
            )
        filename = timezone.localtime().strftime("audit_logs_%Y%m%d_%H%M%S.csv")
        return StreamingHttpResponse(
            csv_export.stream(queryset),
            content_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
