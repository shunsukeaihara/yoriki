"""予算（計上先）を見られる人（design.md §9.1・§9.6・§9.7、authorization.md §11）。

業務画面の「利用量」では、所属している部門と管理できる部門を、全社・システムのタスクを管理できる人と所属のない人
（自分の利用が入る）にはシステムの枠を見せる。予算の管理者（`usage.view_budget`・`usage.change_budget`）は管理画面ですべての計上先を見る
"""

from django.contrib.auth import get_user_model
from django.db.models import Q, QuerySet

from task.models import SCOPE_PERMISSIONS, TaskScope
from user.models import Department, DepartmentMembership
from utils.permissions import AppPermission

from .models import Budget, BudgetKind

VIEW_BUDGET = "usage.view_budget"
CHANGE_BUDGET = "usage.change_budget"
SYSTEM_PERMISSIONS = (SCOPE_PERMISSIONS[TaskScope.COMPANY], SCOPE_PERMISSIONS[TaskScope.SYSTEM])


def visible_departments(user) -> QuerySet[Department]:
    """利用量を見られる部門：所属している部門と管理できる部門"""
    return (Department.objects.joined_by(user) | Department.objects.manageable_by(user)).distinct()


def sees_system(user) -> bool:
    """システムの枠を見られるか：全社・システムのタスクを管理できる人と、所属のない人"""
    if not user.is_active:
        return False
    return any(user.has_perm(p.perm) for p in SYSTEM_PERMISSIONS) or not Department.objects.joined_by(user).exists()


def visible_budgets(user) -> QuerySet[Budget]:
    """業務画面の「利用量」で見られる計上先"""
    condition = Q(kind=BudgetKind.DEPARTMENT, department__in=visible_departments(user).values("pk"))
    if sees_system(user):
        condition |= Q(kind=BudgetKind.SYSTEM)
    return Budget.objects.filter(condition)


def notified_budgets(user) -> QuerySet[Budget]:
    """予算の通知を見られる計上先：業務画面で見られるものと、予算の管理者にはすべて"""
    if user.is_active and (user.has_perm(VIEW_BUDGET) or user.has_perm(CHANGE_BUDGET)):
        return Budget.objects.all()
    return visible_budgets(user)


def recipients(budget: Budget) -> list:
    """予算の通知の受け手（design.md §9.6）。業務画面でその計上先を見られる人と、予算の管理者。
    システム用のユーザーには送らない"""
    users = get_user_model().objects
    condition = Q(pk__in=users.with_permission(CHANGE_BUDGET).values("pk"))
    if budget.kind == BudgetKind.DEPARTMENT:
        if budget.department is not None and not budget.department.deleted:
            condition |= Q(department_memberships__department=budget.department) | Q(
                pk__in=users.with_permission(AppPermission.MANAGE_ALL_DEPARTMENTS).values("pk")
            )
    else:
        for perm in SYSTEM_PERMISSIONS:
            condition |= Q(pk__in=users.with_permission(perm).values("pk"))
        joined = DepartmentMembership.objects.filter(department__in=Department.objects.active()).values("user")
        condition |= ~Q(pk__in=joined)
    return list(users.filter(condition, is_active=True, is_system=False).distinct().order_by("pk"))
