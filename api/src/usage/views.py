from django.db.models import F
from django.utils.translation import gettext as _
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.mixins import ListModelMixin, RetrieveModelMixin, UpdateModelMixin
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.viewsets import GenericViewSet

from user.models import Department
from utils.permissions import AppUser, ModelPermissions

from . import access, breakdown
from .budget import MonthUsage
from .models import Budget, BudgetKind, BudgetSettings
from .serializers import (
    MONTH_FORMAT,
    BudgetSettingsSerializer,
    BudgetUsageSerializer,
    DepartmentBudgetSerializer,
    MyBudgetSerializer,
    MyUsageSerializer,
    UsageMonthsSerializer,
    department_budget,
)

# 内訳を出す計上先：（計上先（まだ行のない部門ならNone）、種類、部門、所属しているか）
UsageTarget = tuple[Budget | None, BudgetKind, Department | None, bool]

MONTH_PARAMETER = OpenApiParameter("month", str, description="月（`YYYY-MM`）。空なら今月")


def requested_month(request):
    month = breakdown.parse_month(request.query_params.get("month"))
    if month is None:
        raise ValidationError({"month": [_("月は YYYY-MM の形で指定してください。")]})
    return month


def months_response():
    return Response({"months": [m.strftime(MONTH_FORMAT) for m in breakdown.available_months()]})


@extend_schema(description="予算の既定の上限と、システムの枠の今月の利用額（design.md §9.1）", tags=["manage/budget"])
class BudgetSettingsAPIView(APIView):
    permission_classes = [ModelPermissions]
    permission_model = Budget
    http_method_names = ["get", "patch", "head", "options"]

    # ModelPermissions はViewSetのactionで判定するので、APIViewではメソッドから決める
    @property
    def action(self) -> str:
        return "retrieve" if self.request.method in ("GET", "HEAD", "OPTIONS") else "partial_update"

    @extend_schema(responses=BudgetSettingsSerializer)
    def get(self, request):
        return Response(BudgetSettingsSerializer(BudgetSettings.load()).data)

    @extend_schema(request=BudgetSettingsSerializer, responses=BudgetSettingsSerializer)
    def patch(self, request):
        serializer = BudgetSettingsSerializer(BudgetSettings.load(), data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


@extend_schema(description="部門の予算（上限の上書きと今月の利用額。design.md §9.1）", tags=["manage/budget"])
class DepartmentBudgetViewSet(ListModelMixin, RetrieveModelMixin, UpdateModelMixin, GenericViewSet):
    permission_classes = [ModelPermissions]
    permission_model = Budget
    lookup_field = "uid"
    queryset = (
        Department.objects.active()
        .select_related("budget")
        .annotate(**{name: F(f"budget__{name}") for name in DepartmentBudgetSerializer.OVERRIDES})
    )
    serializer_class = DepartmentBudgetSerializer
    search_fields = ("name",)
    ordering = ("name", "pk")
    http_method_names = ["get", "patch", "head", "options"]


@extend_schema(
    description=(
        "自分が見られる予算の今月の利用額・上限・残額。所属している部門と管理できる部門、全社・システムのタスクを"
        "管理できる人にはシステムの枠（design.md §9.1）"
    ),
    tags=["app/budget"],
)
class MyBudgetsAPIView(APIView):
    permission_classes = [AppUser]

    @extend_schema(responses=MyBudgetSerializer(many=True))
    def get(self, request):
        user = request.user
        usage = MonthUsage()
        joined = set(Department.objects.joined_by(user).values_list("pk", flat=True))
        departments = access.visible_departments(user)
        entries = [
            MyBudgetSerializer.entry(
                BudgetKind.DEPARTMENT, d, usage.status(department_budget(d)), joined=d.pk in joined
            )
            for d in departments.select_related("budget").order_by("name", "pk")
        ]
        if access.sees_system(user):
            # 所属のない人の利用はシステムの枠に入るので、その人にも見せる
            entries.append(MyBudgetSerializer.entry(BudgetKind.SYSTEM, None, usage.status(Budget.system())))
        return Response(MyBudgetSerializer(entries, many=True).data)


@extend_schema(description="利用量の内訳で選べる月（design.md §9.7）", tags=["app/budget"])
class MyUsageMonthsAPIView(APIView):
    permission_classes = [AppUser]

    @extend_schema(responses=UsageMonthsSerializer)
    def get(self, request):
        return months_response()


@extend_schema(
    description="自分の利用の月の利用額・実行回数と、会話ごと・タスクごとの内訳（計上先をまたぐ。design.md §9.7）",
    tags=["app/budget"],
)
class MyUsageAPIView(APIView):
    permission_classes = [AppUser]

    @extend_schema(parameters=[MONTH_PARAMETER], responses=MyUsageSerializer)
    def get(self, request):
        return Response(MyUsageSerializer(MyUsageSerializer.entry(request.user, requested_month(request))).data)


@extend_schema(
    description=(
        "自分が見られる計上先（/my/budgets/ と同じ）の、月の利用額・実行回数と、人ごと・タスクごとの内訳"
        "（design.md §9.7）"
    ),
    tags=["app/budget"],
)
class MyBudgetUsageAPIView(APIView):
    permission_classes = [AppUser]

    @extend_schema(parameters=[MONTH_PARAMETER], responses=BudgetUsageSerializer(many=True))
    def get(self, request):
        user = request.user
        month = requested_month(request)
        joined = set(Department.objects.joined_by(user).values_list("pk", flat=True))
        targets: list[UsageTarget] = [
            (department_budget(d), BudgetKind.DEPARTMENT, d, d.pk in joined)
            for d in access.visible_departments(user).select_related("budget").order_by("name", "pk")
        ]
        if access.sees_system(user):
            targets.append((Budget.system(), BudgetKind.SYSTEM, None, False))
        return Response(BudgetUsageSerializer(BudgetUsageSerializer.entries(targets, month), many=True).data)


@extend_schema(description="利用量の内訳で選べる月（design.md §9.7）", tags=["manage/budget"])
class BudgetUsageMonthsAPIView(APIView):
    permission_classes = [ModelPermissions]
    permission_model = Budget
    action = "retrieve"

    @extend_schema(responses=UsageMonthsSerializer)
    def get(self, request):
        return months_response()


@extend_schema(
    description="計上先の月の利用額・実行回数と、人ごと・タスクごとの内訳（design.md §9.7）",
    tags=["manage/budget"],
)
class BudgetUsageAPIView(APIView):
    permission_classes = [ModelPermissions]
    permission_model = Budget
    action = "retrieve"

    @extend_schema(
        parameters=[
            MONTH_PARAMETER,
            OpenApiParameter("budget", str, required=True, description="部門のID、またはシステムの枠なら `system`"),
        ],
        responses=BudgetUsageSerializer,
    )
    def get(self, request):
        month = requested_month(request)
        ref = request.query_params.get("budget") or ""
        target: UsageTarget
        if ref == "system":
            target = (Budget.system(), BudgetKind.SYSTEM, None, False)
        else:
            department = Department.objects.active().select_related("budget").filter(uid=ref).first()
            if department is None:
                raise NotFound()
            target = (department_budget(department), BudgetKind.DEPARTMENT, department, False)
        [entry] = BudgetUsageSerializer.entries([target], month)
        return Response(BudgetUsageSerializer(entry).data)
