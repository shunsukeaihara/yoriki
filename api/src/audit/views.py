from datetime import datetime, time, timedelta

from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_filters import rest_framework as filters
from drf_spectacular.utils import extend_schema
from rest_framework import mixins
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet

from user.models import User
from user.serializers import MinimumUserSerializer
from utils.permissions import require_permission

from .serializers import AuditLogContentTypeSerializer, AuditLogSerializer, content_type_key, content_type_label

SYSTEM_ACTOR = "system"


def _start_of(day) -> datetime:
    """基盤のタイムゾーン（既定は日本時間）での、その日の0時"""
    return timezone.make_aware(datetime.combine(day, time.min))


class AuditLogFilter(filters.FilterSet):
    content_type = filters.CharFilter(label=_("対象の種類（<app_label>.<model>）"), method="filter_content_type")
    actor = filters.CharFilter(
        label=_("操作した人（ユーザーのID。system は操作した人のない記録）"), method="filter_actor"
    )
    timestamp_from = filters.DateFilter(label=_("この日から（その日を含む）"), method="filter_from")
    timestamp_to = filters.DateFilter(label=_("この日まで（その日を含む）"), method="filter_to")

    class Meta:
        model = LogEntry
        fields = ["content_type", "actor", "timestamp_from", "timestamp_to"]

    def filter_content_type(self, queryset, name, value):
        app_label, _sep, model = value.partition(".")
        return queryset.filter(content_type__app_label=app_label, content_type__model=model)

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
