from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import (
    BudgetSettingsAPIView,
    BudgetUsageAPIView,
    BudgetUsageMonthsAPIView,
    DepartmentBudgetViewSet,
    MyBudgetsAPIView,
    MyBudgetUsageAPIView,
    MyUsageAPIView,
    MyUsageMonthsAPIView,
)

router = DefaultRouter()

router.register("v1/budgets/departments", DepartmentBudgetViewSet, basename="department_budget_viewset")

urlpatterns = [
    path("v1/budgets/settings/", BudgetSettingsAPIView.as_view()),
    path("v1/budgets/usage/", BudgetUsageAPIView.as_view()),
    path("v1/budgets/months/", BudgetUsageMonthsAPIView.as_view()),
    path("app/v1/my/budgets/", MyBudgetsAPIView.as_view()),
    path("app/v1/my/budgets/usage/", MyBudgetUsageAPIView.as_view()),
    path("app/v1/my/usage/", MyUsageAPIView.as_view()),
    path("app/v1/my/usage/months/", MyUsageMonthsAPIView.as_view()),
    *router.urls,
]
