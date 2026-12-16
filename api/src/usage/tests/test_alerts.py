"""上限に達したこと・近づいたことの通知（design.md §9.6）。送るとき、1回だけ、受け手、通知欄での見え方"""

from decimal import Decimal

import pytest

from delivery.models import Notification, NotificationEvent
from llm.factories import ModelProfileFactory
from llm.providers.base import Usage
from run.factories import RunFactory
from run.models import RunStatus
from usage import alerts
from usage import budget as budgets
from usage.models import Budget, BudgetAlert, BudgetAlertKind, BudgetSettings, UsageLedger, UsagePurpose
from user.factories import DepartmentFactory, DepartmentMembershipFactory, UserFactory, grant
from user.models import system_user
from utils.permissions import AppPermission

pytestmark = pytest.mark.django_db

NOTIFICATIONS = "/api/app/v1/notifications/"


@pytest.fixture(name="department")
def fixture_department():
    department = DepartmentFactory.create(name="営業")
    budget = Budget.for_department(department)
    budget.monthly_limit = Decimal(10)
    budget.save()
    return department


@pytest.fixture(name="member")
def fixture_member(department):
    return DepartmentMembershipFactory.create(department=department).user


def spend(budget: Budget, amount: str, run=None) -> UsageLedger:
    run = run or RunFactory.create(budget=budget)
    return UsageLedger.objects.create(
        owner=run.owner,
        run=run,
        budget=budget,
        model_version=run.model_version,
        purpose=UsagePurpose.STEP,
        input_tokens=0,
        output_tokens=0,
        cost=Decimal(amount),
    )


def alerted(budget: Budget) -> list[int]:
    return list(BudgetAlert.objects.filter(budget=budget).order_by("kind").values_list("kind", flat=True))


def receivers(budget: Budget, kind: BudgetAlertKind) -> set:
    return set(
        Notification.objects.filter(budget_alert__budget=budget, budget_alert__kind=kind).values_list(
            "user_id", flat=True
        )
    )


def test_usage_reaching_80_percent_and_the_limit(department, member, django_capture_on_commit_callbacks):
    budget = department.budget
    admin = grant(UserFactory.create(), "usage.change_budget")
    outsider = DepartmentMembershipFactory.create().user
    with django_capture_on_commit_callbacks(execute=True):
        spend(budget, "7")
        alerts.after_usage(budget.pk)
    assert alerted(budget) == []

    with django_capture_on_commit_callbacks(execute=True):
        spend(budget, "1")
        alerts.after_usage(budget.pk)
        alerts.after_usage(budget.pk)  # 同じ月・同じ種類は1回だけ
    assert alerted(budget) == [BudgetAlertKind.BUDGET_WARNING]
    assert receivers(budget, BudgetAlertKind.BUDGET_WARNING) == {member.pk, admin.pk}
    assert outsider.pk not in receivers(budget, BudgetAlertKind.BUDGET_WARNING)
    alert = BudgetAlert.objects.get(budget=budget)
    assert (alert.amount, alert.limit) == (Decimal("8.00"), Decimal("10.00"))

    with django_capture_on_commit_callbacks(execute=True):
        spend(budget, "2")
        alerts.after_usage(budget.pk)
    assert alerted(budget) == [BudgetAlertKind.BUDGET_WARNING, BudgetAlertKind.BUDGET_REACHED]
    assert Notification.objects.filter(user=member, event_type=NotificationEvent.BUDGET).count() == 2


def test_reaching_the_limit_at_once_skips_the_warning(department, member, django_capture_on_commit_callbacks):
    budget = department.budget
    with django_capture_on_commit_callbacks(execute=True):
        spend(budget, "12")
        alerts.after_usage(budget.pk)
    with django_capture_on_commit_callbacks(execute=True):
        alerts.after_usage(budget.pk)
    # 8割の記録も作るが、通知は達したことだけ
    assert alerted(budget) == [BudgetAlertKind.BUDGET_WARNING, BudgetAlertKind.BUDGET_REACHED]
    assert Notification.objects.filter(user=member).count() == 1


def test_unlimited_or_zero_budget_is_not_alerted(department, member, django_capture_on_commit_callbacks):
    budget = department.budget
    for limit in (None, Decimal(0)):
        budget.monthly_limit = limit
        budget.save()
        with django_capture_on_commit_callbacks(execute=True):
            spend(budget, "5")
            alerts.after_usage(budget.pk)
    assert alerted(budget) == []


def test_recording_usage_checks_the_limit(department, member, django_capture_on_commit_callbacks):
    budget = department.budget
    profile = ModelProfileFactory.create(version__input_price=Decimal(10_000), version__output_price=Decimal(0))
    run = RunFactory.create(budget=budget, conversation__model_profile=profile)
    with django_capture_on_commit_callbacks(execute=True):
        UsageLedger.record(
            run=run,
            model_version=profile.current_version,
            purpose=UsagePurpose.STEP,
            usage=Usage(input_tokens=900, output_tokens=0),  # 9ドル,
        )
    assert alerted(budget) == [BudgetAlertKind.BUDGET_WARNING]


def test_failed_reservations_are_alerted(department, member, django_capture_on_commit_callbacks):
    budget = department.budget
    run = RunFactory.create(budget=budget, status=RunStatus.RUNNING)
    spend(budget, "9.5", run=run)
    with django_capture_on_commit_callbacks(execute=True), pytest.raises(budgets.BudgetExhausted):
        budgets.reserve(run, None, Decimal(1))
    assert BudgetAlertKind.BUDGET_REACHED in alerted(budget)

    other = DepartmentFactory.create()
    other_budget = Budget.for_department(other)
    defaults = BudgetSettings.load()
    defaults.run_cost_limit = Decimal(1)
    defaults.save()
    run = RunFactory.create(budget=other_budget, status=RunStatus.RUNNING)
    spend(other_budget, "0.4", run=run)
    with django_capture_on_commit_callbacks(execute=True), pytest.raises(budgets.RunCostExhausted):
        budgets.reserve(run, None, Decimal(2))
    assert alerted(other_budget) == [BudgetAlertKind.RUN_COST]
    alert = BudgetAlert.objects.get(budget=other_budget)
    # 利用額はそのRunのもの
    assert (alert.amount, alert.limit) == (Decimal("0.40"), Decimal(1))


def test_reaching_the_run_limits_on_acceptance(department, member, django_capture_on_commit_callbacks):
    budget = department.budget
    budget.monthly_runs = 2
    budget.concurrent_runs = 3
    budget.save()
    RunFactory.create(budget=budget, status=RunStatus.RUNNING)
    with django_capture_on_commit_callbacks(execute=True):
        budgets.check(budget, lock=False)  # 受付と同じ判定を見せるだけなら送らない
    assert alerted(budget) == []
    with django_capture_on_commit_callbacks(execute=True):
        budgets.check(budget)
    assert alerted(budget) == [BudgetAlertKind.MONTHLY_RUNS]

    RunFactory.create(budget=budget, status=RunStatus.RUNNING)
    budget.monthly_runs = None
    budget.save()
    with django_capture_on_commit_callbacks(execute=True):
        budgets.check(budget)
    assert alerted(budget) == [BudgetAlertKind.MONTHLY_RUNS, BudgetAlertKind.CONCURRENT_RUNS]
    alert = BudgetAlert.objects.get(budget=budget, kind=BudgetAlertKind.CONCURRENT_RUNS)
    assert (alert.count, alert.limit) == (3, Decimal(3))


def test_system_budget_recipients(django_capture_on_commit_callbacks):
    unaffiliated = UserFactory.create()
    company = grant(DepartmentMembershipFactory.create().user, AppPermission.MANAGE_COMPANY_TASKS)
    member = DepartmentMembershipFactory.create().user
    inactive = UserFactory.create(is_active=False)
    system_user()
    budget = Budget.system()
    with django_capture_on_commit_callbacks(execute=True):
        alerts.report(budget.pk, BudgetAlertKind.MONTHLY_RUNS, count=5, limit=5)
    users = receivers(budget, BudgetAlertKind.MONTHLY_RUNS)
    assert unaffiliated.pk in users
    assert company.pk in users
    assert member.pk not in users
    assert inactive.pk not in users
    assert not Notification.objects.filter(user__is_system=True).exists()


def test_rolled_back_acceptance_sends_nothing(department, member, django_capture_on_commit_callbacks):
    from django.db import transaction  # noqa: PLC0415

    budget = department.budget
    budget.monthly_runs = 1
    budget.save()
    with django_capture_on_commit_callbacks(execute=True):
        try:
            with transaction.atomic():
                budgets.check(budget)
                raise RuntimeError("受付の続きで断った")
        except RuntimeError:
            pass
    assert alerted(budget) == []


def test_notification_list_shows_budget_alerts(api_client, department, member, django_capture_on_commit_callbacks):
    budget = department.budget
    admin = grant(UserFactory.create(), "usage.change_budget")
    with django_capture_on_commit_callbacks(execute=True):
        spend(budget, "8")
        alerts.after_usage(budget.pk)

    api_client.force_login(member)
    items = api_client.get(NOTIFICATIONS).json()["results"]
    assert len(items) == 1
    assert items[0]["event_type"] == "budget.alert"
    assert items[0]["task"] is None
    alert = items[0]["budget_alert"]
    assert alert["kind"] == BudgetAlertKind.BUDGET_WARNING
    assert alert["budget"]["department"]["name"] == "営業"
    assert (alert["amount"], alert["limit"], alert["in_usage"]) == ("8.00", "10.00", True)

    # 予算の管理者は業務画面ではこの部門を見られないので、管理画面で見る
    api_client.force_login(admin)
    items = api_client.get(NOTIFICATIONS).json()["results"]
    assert items[0]["budget_alert"]["in_usage"] is False

    # 所属を外れたら見せない
    member.department_memberships.all().delete()
    api_client.force_login(member)
    assert api_client.get(NOTIFICATIONS).json()["results"] == []
    assert api_client.get(f"{NOTIFICATIONS}unread_count/").json() == {"unread": 0}
