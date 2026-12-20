"""タスク単位の受付頻度と同時実行数（design.md §9.3）。受付での確認、数えるRun、入口の応答、APIでの設定"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from artifact.models import BlobObject
from delivery.models import Notification, NotificationEvent
from llm.factories import ModelProfileFactory
from run.factories import RunFactory
from run.models import Run, RunLaunch, RunStatus, RunTrigger
from task.dispatch import start_task_run
from task.errors import CannotRun, RunLimitReached
from task.factories import TaskDefinitionFactory
from task.limits import check_run_limits, effective_limits, send
from task.models import TaskDefinition, TaskLimitAlert, TaskLimitKind, TaskScope, TriggerReceipt
from task.tests.test_api import _create
from task.tests.test_chat_launch import _launch
from task.tests.test_fix_chat import _fix
from task.tests.test_webhook import (  # noqa: F401  fixtureを使う
    _payload,
    _preview,
    _send,
    fixture_manager,
    fixture_task,
    fixture_webhook,
)
from usage.models import Budget, BudgetKind, BudgetSettings
from user.factories import DepartmentMembershipFactory, UserFactory, grant
from utils.permissions import AppPermission

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("default_runtime")]


def _limit(task: TaskDefinition, **values) -> None:
    TaskDefinition.objects.filter(pk=task.pk).update(**values)
    task.refresh_from_db()


def _run(task: TaskDefinition, launch=RunLaunch.MANUAL, **kwargs) -> Run:
    return RunFactory.create(task=task, trigger=RunTrigger.TASK, launch=launch, **kwargs)


def _manual(api_client, user, task):
    api_client.force_login(user)
    return api_client.post(f"/api/app/v1/tasks/{task.uid}/run/", {"inputs": {"vendor": "A商事"}}, format="json")


# --- 数えるRun ---


def test_no_limit_by_default(task):
    assert (task.hourly_runs_limit, task.concurrent_runs_limit) == (None, None)
    for _ in range(3):
        _run(task, status=RunStatus.RUNNING)
    check_run_limits(task)


def test_hourly_limit_counts_production_runs_accepted_in_the_last_hour(task):
    _limit(task, hourly_runs_limit=3)
    # 終わったRunも数える。1時間より前のRun、修正チャットのRun、ほかのタスクのRunは数えない
    _run(task, status=RunStatus.FAILED)
    _run(task, RunLaunch.WEBHOOK, status=RunStatus.COMPLETED)
    old = _run(task, RunLaunch.CHAT)
    Run.objects.filter(pk=old.pk).update(created=timezone.now() - timedelta(hours=1, seconds=1))
    _run(task, RunLaunch.FIX)
    RunFactory.create(trigger=RunTrigger.TASK, launch=RunLaunch.MANUAL)
    check_run_limits(task)

    _run(task, RunLaunch.CHAT, status=RunStatus.CANCELLED)
    with pytest.raises(RunLimitReached, match="1時間あたりの実行回数の上限（3回）"):
        check_run_limits(task)


def test_concurrent_limit_does_not_count_waiting_for_the_user_or_finished(task):
    _limit(task, concurrent_runs_limit=5)
    for status in (RunStatus.WAITING_USER, RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED):
        _run(task, status=status)
    _run(task, RunLaunch.FIX, status=RunStatus.RUNNING)
    counted = (
        RunStatus.QUEUED,
        RunStatus.RUNNING,
        RunStatus.RETRY_WAIT,
        RunStatus.CANCELLING,
        RunStatus.WAITING_BACKGROUND,
    )
    for status in counted[:4]:
        _run(task, status=status)
    check_run_limits(task)
    _run(task, RunLaunch.WEBHOOK, status=counted[4])
    with pytest.raises(RunLimitReached, match="同時に動かせる数の上限（5件）"):
        check_run_limits(task)


def test_the_defaults_apply_when_the_task_has_no_value(task):
    defaults = BudgetSettings.load()
    defaults.task_concurrent_runs = 1
    defaults.task_hourly_runs = 10
    defaults.save()
    assert effective_limits(task) == (10, 1)
    _run(task, status=RunStatus.RUNNING)
    with pytest.raises(RunLimitReached, match="同時に動かせる数の上限（1件）"):
        check_run_limits(task)
    # タスクの値は既定より優先する（既定より大きくもできる）
    _limit(task, concurrent_runs_limit=2)
    assert effective_limits(task) == (10, 2)
    check_run_limits(task)


def test_zero_refuses_every_production_run(task):
    _limit(task, hourly_runs_limit=0)
    with pytest.raises(RunLimitReached, match="実行を受け付けない設定"):
        check_run_limits(task)


# --- 上限に達した通知 ---


def _limit_notifications(user=None):
    rows = Notification.objects.filter(event_type=NotificationEvent.TASK_LIMIT)
    return rows if user is None else rows.filter(user=user)


def test_reaching_the_limit_notifies_the_managers_once_a_day(
    api_client, manager, task, django_capture_on_commit_callbacks
):
    other = grant(UserFactory.create(), AppPermission.MANAGE_COMPANY_TASKS)
    UserFactory.create()  # 管理できない人には送らない
    _limit(task, hourly_runs_limit=2)
    with django_capture_on_commit_callbacks(execute=True):
        assert _manual(api_client, manager, task).status_code == 201
    assert not _limit_notifications().exists()
    # 受け付けたRunで上限の数になったときに知らせる
    with django_capture_on_commit_callbacks(execute=True):
        assert _manual(api_client, manager, task).status_code == 201
    rows = list(_limit_notifications().order_by("user_id"))
    assert [n.user_id for n in rows] == sorted([manager.pk, other.pk])
    assert rows[0].task_id == task.pk
    assert rows[0].task_name == "請求書チェック"
    assert "1時間あたりの実行回数の上限（2回）に達しました" in rows[0].message
    assert TaskLimitAlert.objects.get().kind == TaskLimitKind.HOURLY_RUNS

    # 断った実行では知らせない。同じ日に再び上限の数になっても知らせない
    with django_capture_on_commit_callbacks(execute=True):
        assert _manual(api_client, manager, task).status_code == 400
    Run.objects.update(created=timezone.now() - timedelta(hours=2))
    for _ in range(2):
        with django_capture_on_commit_callbacks(execute=True):
            assert _manual(api_client, manager, task).status_code == 201
    assert _limit_notifications().count() == 2


def test_the_concurrent_limit_is_noticed_separately(task, manager):
    _limit(task, concurrent_runs_limit=1, hourly_runs_limit=1)
    day = timezone.localdate()
    assert send(task.pk, TaskLimitKind.HOURLY_RUNS, day, 1) is not None
    assert send(task.pk, TaskLimitKind.CONCURRENT_RUNS, day, 1) is not None
    assert send(task.pk, TaskLimitKind.CONCURRENT_RUNS, day, 1) is None
    assert send(task.pk, TaskLimitKind.CONCURRENT_RUNS, day + timedelta(days=1), 1) is not None
    assert "同時実行数の上限（1件）に達しました" in _limit_notifications(manager).last().message
    assert _limit_notifications(manager).count() == 3


def test_a_personal_task_notifies_its_owner(app_user):
    task = TaskDefinitionFactory.create(scope=TaskScope.PERSONAL, owner=app_user)
    send(task.pk, TaskLimitKind.HOURLY_RUNS, timezone.localdate(), 3)
    assert [n.user_id for n in _limit_notifications()] == [app_user.pk]


# --- 受付 ---


def test_manual_runs_wait_at_the_concurrent_limit_and_are_refused_at_the_hourly_limit(api_client, manager, task):
    _limit(task, concurrent_runs_limit=1)
    first = _manual(api_client, manager, task)
    assert first.status_code == 201, first.json()
    # 同時実行数の上限では断らず、空き待ちにする（design.md §9.8）
    res = _manual(api_client, manager, task)
    assert res.status_code == 201, res.json()
    assert [r.status for r in Run.objects.order_by("pk")] == [RunStatus.QUEUED, RunStatus.WAITING_SLOT]

    _limit(task, concurrent_runs_limit=None, hourly_runs_limit=2)
    res = _manual(api_client, manager, task)
    assert res.status_code == 400
    assert "1時間あたりの実行回数の上限（2回）" in res.json()["non_field_errors"][0]


def test_chat_launches_are_refused_at_the_limit(api_client, app_user, task):
    _limit(task, chat_launchable=True, hourly_runs_limit=1)
    assert _launch(api_client, app_user, task).status_code == 201
    res = _launch(api_client, app_user, task)
    assert res.status_code == 400
    assert "1時間あたりの実行回数" in res.json()["non_field_errors"][0]
    assert Run.objects.count() == 1


def test_fix_chat_runs_are_neither_counted_nor_refused(api_client, manager, task):
    _limit(task, hourly_runs_limit=1, concurrent_runs_limit=1)
    # 修正チャットの実行は上限に達していても動かせ、本番の実行の枠を使わない
    _fix(api_client, manager, task)
    _fix(api_client, manager, task)
    assert _manual(api_client, manager, task).status_code == 201
    assert _manual(api_client, manager, task).status_code == 400
    _fix(api_client, manager, task)
    assert Run.objects.filter(launch=RunLaunch.FIX).count() == 3


def test_the_limits_of_the_budget_also_apply(manager, task):
    _limit(task, concurrent_runs_limit=10)
    settings = BudgetSettings.load()
    settings.system_concurrent_runs = 1
    settings.system_monthly_runs = 3
    settings.save()
    start_task_run(task, inputs={"vendor": "A商事"}, actor=manager, launch=RunLaunch.MANUAL)
    # 計上先の同時実行数でも空き待ちにする。月の実行回数には数える（design.md §9.8）
    run = start_task_run(task, inputs={"vendor": "A商事"}, actor=manager, launch=RunLaunch.MANUAL)
    assert run.status == RunStatus.WAITING_SLOT
    start_task_run(task, inputs={"vendor": "A商事"}, actor=manager, launch=RunLaunch.MANUAL)
    with pytest.raises(CannotRun, match=r"「.+」の今月の実行回数の上限（3回）"):
        start_task_run(task, inputs={"vendor": "A商事"}, actor=manager, launch=RunLaunch.MANUAL)


# --- 入口 ---


def test_a_webhook_is_refused_with_429_and_leaves_nothing(api_client, task, webhook):
    _binding, key = webhook
    _limit(task, hourly_runs_limit=1)
    first = _send(api_client, task, key, _payload("evt-1"))
    assert first.status_code == 202, first.json()
    blobs = BlobObject.objects.count()

    res = _send(api_client, task, key, _payload("evt-2"))
    assert res.status_code == 429
    # タスクの設定の中身（上限の値）は送り元に返さない
    assert res.json() == {
        "code": "task_run_limit",
        "detail": "このタスクの受付の上限に達しています。しばらくしてから送り直してください",
    }
    assert Run.objects.count() == 1
    assert TriggerReceipt.objects.count() == 1
    assert BlobObject.objects.count() == blobs

    # 受付済みのイベントの再送には、上限に達していても同じRunを返す
    again = _send(api_client, task, key, _payload("evt-1"))
    assert (again.status_code, again.json()["run_id"]) == (200, first.json()["run_id"])

    # 断ったイベントは、時間をおいて同じイベントIDで送り直せば受け付ける
    Run.objects.update(created=timezone.now() - timedelta(hours=2))
    assert _send(api_client, task, key, _payload("evt-2")).status_code == 202


def test_preview_does_not_notify(api_client, manager, task, webhook, django_capture_on_commit_callbacks):
    binding, _key = webhook
    _limit(task, hourly_runs_limit=1)
    api_client.force_login(manager)
    with django_capture_on_commit_callbacks(execute=True):
        assert _preview(api_client, binding, _payload()).json()["outcome"] != "refused"
    assert not TaskLimitAlert.objects.exists()
    assert not _limit_notifications().exists()


def test_preview_reports_the_limit(api_client, manager, task, webhook):
    binding, _key = webhook
    _limit(task, hourly_runs_limit=1)
    _run(task, status=RunStatus.COMPLETED)
    api_client.force_login(manager)
    body = _preview(api_client, binding, _payload()).json()
    assert body["outcome"] == "refused"
    assert "1時間あたりの実行回数の上限（1回）" in body["run_problems"][0]


def test_preview_accepts_a_request_that_would_wait(api_client, manager, task, webhook, monkeypatch):
    binding, _key = webhook
    _limit(task, concurrent_runs_limit=1)
    _run(task, status=RunStatus.RUNNING)
    api_client.force_login(manager)
    assert _preview(api_client, binding, _payload()).json()["outcome"] == "accepted"
    # 空き待ちにできる数を超えるなら断る
    monkeypatch.setattr("task.limits.MAX_WAITING_RUNS", 1)
    _run(task, RunLaunch.WEBHOOK, status=RunStatus.WAITING_SLOT)
    body = _preview(api_client, binding, _payload()).json()
    assert body["outcome"] == "refused"
    assert "空きを待っている実行が上限（1件）" in body["run_problems"][0]


# --- 設定（タスクを管理できる人。版の外） ---


def test_limits_are_set_outside_the_revision(api_client, manager, task):
    api_client.force_login(manager)
    url = f"/api/app/v1/tasks/{task.uid}/"
    data = api_client.get(url).json()
    assert (data["hourly_runs_limit"], data["concurrent_runs_limit"]) == (None, None)

    res = api_client.patch(url, {"version": 1, "hourly_runs_limit": 30, "concurrent_runs_limit": 2}, format="json")
    assert res.status_code == 200, res.json()
    data = res.json()
    assert (data["hourly_runs_limit"], data["concurrent_runs_limit"], data["version"]) == (30, 2, 1)
    # 送った項目だけを変える。空にすれば無制限に戻る
    res = api_client.patch(url, {"version": 1, "hourly_runs_limit": None}, format="json")
    assert (res.json()["hourly_runs_limit"], res.json()["concurrent_runs_limit"]) == (None, 2)
    res = api_client.patch(url, {"version": 1, "description": "直した"}, format="json")
    assert (res.json()["concurrent_runs_limit"], res.json()["version"]) == (2, 2)

    # 0なら本番の実行を受け付けない
    for value in (-1, 100_001):
        res = api_client.patch(url, {"version": 2, "concurrent_runs_limit": value}, format="json")
        assert res.status_code == 400, value
        assert "concurrent_runs_limit" in res.json()
    res = api_client.patch(url, {"version": 2, "concurrent_runs_limit": 0}, format="json")
    assert (res.status_code, res.json()["concurrent_runs_limit"]) == (200, 0)


def test_limits_can_be_set_on_creation(api_client, app_user):
    model = ModelProfileFactory.create(version__supports_tools=True)
    res = _create(api_client, app_user, model, hourly_runs_limit=5)
    assert res.status_code == 201, res.json()
    assert (res.json()["hourly_runs_limit"], res.json()["concurrent_runs_limit"]) == (5, None)
    task = TaskDefinition.objects.get(uid=res.json()["id"])
    assert task.hourly_runs_limit == 5


def test_run_cost_limit_only_lowers_the_budget(api_client, manager, task):
    api_client.force_login(manager)
    url = f"/api/app/v1/tasks/{task.uid}/"
    defaults = BudgetSettings.load()
    defaults.run_cost_limit = Decimal(2)
    defaults.save()
    # 全社のタスクはシステムの枠の上限（既定）を超えられない
    res = api_client.patch(url, {"version": 1, "run_cost_limit": "2.5"}, format="json")
    assert res.status_code == 400
    assert "計上先の予算の上限（2.00米ドル）以下" in res.json()["run_cost_limit"][0]
    assert api_client.patch(url, {"version": 1, "run_cost_limit": "0"}, format="json").status_code == 400
    res = api_client.patch(url, {"version": 1, "run_cost_limit": "1.5"}, format="json")
    assert (res.status_code, res.json()["run_cost_limit"]) == (200, "1.50")
    # 予算の上限が無制限なら、いくらでも
    defaults.run_cost_limit = None
    defaults.save()
    res = api_client.patch(url, {"version": 1, "run_cost_limit": "100"}, format="json")
    assert (res.status_code, res.json()["version"]) == (200, 1)


def test_a_personal_task_is_checked_against_the_chosen_department(api_client, app_user):
    sales = DepartmentMembershipFactory.create(user=app_user).department
    task = TaskDefinitionFactory.create(scope=TaskScope.PERSONAL, owner=app_user)
    Budget.objects.update_or_create(
        kind=BudgetKind.DEPARTMENT, department=sales, defaults={"run_cost_limit": Decimal(1)}
    )
    api_client.force_login(app_user)
    url = f"/api/app/v1/tasks/{task.uid}/"
    body = {"version": 1, "budget_department": sales.uid, "run_cost_limit": "3"}
    assert api_client.patch(url, body, format="json").status_code == 400
    # 上書きのないほかの部門（既定は無制限）
    body["budget_department"] = DepartmentMembershipFactory.create(user=app_user).department.uid
    res = api_client.patch(url, body, format="json")
    assert res.status_code == 200, res.json()


def test_the_detail_shows_the_values_an_empty_limit_follows(api_client, manager, task):
    defaults = BudgetSettings.load()
    defaults.task_hourly_runs = 20
    defaults.run_cost_limit = Decimal("1.5")
    defaults.save()
    api_client.force_login(manager)
    data = api_client.get(f"/api/app/v1/tasks/{task.uid}/").json()
    assert data["limit_defaults"] == {"hourly_runs": 20, "concurrent_runs": None, "run_cost": "1.50"}
