"""空き待ち（design.md §9.8）。同時実行数の上限に達したタスクの本番の実行を空き待ちで受け付け、空いたら始める"""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from delivery.models import Notification, NotificationEvent
from run.models import Run, RunDispatch, RunEndReason, RunEvent, RunEventKind, RunLaunch, RunStatus
from task.dispatch import start_task_run
from task.errors import CannotRun, RunLimitReached
from task.factories import TaskDefinitionFactory
from task.models import TaskDefinition, TaskLimitAlert, TaskScope
from task.tests.test_fix_chat import _fix
from task.tests.test_webhook import (  # noqa: F401  fixtureを使う
    INPUTS,
    _payload,
    _send,
    fixture_manager,
    fixture_task,
    fixture_webhook,
    notified,
)
from task.waiting import reconcile_waiting_runs, start_waiting_runs
from usage.models import BudgetAlert, BudgetSettings

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("default_runtime")]


def _limit(task: TaskDefinition, **values) -> None:
    TaskDefinition.objects.filter(pk=task.pk).update(**values)
    task.refresh_from_db()


def _system_limit(**values) -> None:
    settings = BudgetSettings.load()
    for name, value in values.items():
        setattr(settings, name, value)
    settings.save()


def _start(task, manager, launch=RunLaunch.MANUAL) -> Run:
    return start_task_run(task, inputs={"vendor": "A商事"}, actor=manager, launch=launch)


def _finish(run: Run, status=RunStatus.COMPLETED) -> None:
    Run.objects.filter(pk=run.pk).update(status=status)


def _statuses(*runs: Run) -> list[int]:
    return [Run.objects.get(pk=r.pk).status for r in runs]


# --- 受付 ---


def test_a_run_over_the_task_limit_waits_without_being_dispatched(task, manager):
    _limit(task, concurrent_runs_limit=1)
    first = _start(task, manager)
    run = _start(task, manager)
    assert (first.status, run.status) == (RunStatus.QUEUED, RunStatus.WAITING_SLOT)
    # 空き待ちのRunはWorkerへ送らない
    assert not RunDispatch.objects.filter(run=run).exists()
    status = RunEvent.objects.get(run=run, kind=RunEventKind.STATUS)
    assert status.data["status"] == RunStatus.WAITING_SLOT
    assert status.comment == "同時に動かせる数の上限に達しているため、空きを待っています。"
    # 空き待ちは同時実行数に数えない。次も空き待ちにする
    assert _start(task, manager).status == RunStatus.WAITING_SLOT


def test_the_number_of_waiting_runs_is_limited(task, manager, monkeypatch):
    monkeypatch.setattr("task.limits.MAX_WAITING_RUNS", 2)
    _limit(task, concurrent_runs_limit=1)
    for _ in range(3):
        _start(task, manager)
    with pytest.raises(RunLimitReached, match="空きを待っている実行が上限（2件）"):
        _start(task, manager)
    # 計上先の同時実行数で待つときも、タスクごとに数える
    _limit(task, concurrent_runs_limit=None)
    _system_limit(system_concurrent_runs=1)
    with pytest.raises(RunLimitReached, match="空きを待っている実行が上限（2件）"):
        _start(task, manager)


def test_zero_limits_still_refuse(task, manager):
    _limit(task, concurrent_runs_limit=0)
    with pytest.raises(RunLimitReached, match="実行を受け付けない設定"):
        _start(task, manager)
    _limit(task, concurrent_runs_limit=None)
    _system_limit(system_concurrent_runs=0)
    with pytest.raises(CannotRun, match="同時に動かせる数の上限（0件）"):
        _start(task, manager)


def test_fix_chat_runs_are_refused_at_the_budget_limit(api_client, task, manager):
    _system_limit(system_concurrent_runs=1)
    _start(task, manager)
    res = _fix(api_client, manager, task)
    assert res.status_code == 400
    assert "同時に動かせる数の上限（1件）" in res.json()["non_field_errors"][0]


def test_a_webhook_over_the_limit_is_accepted_and_waits(api_client, task, webhook, monkeypatch):
    _binding, key = webhook
    _limit(task, concurrent_runs_limit=1)
    assert _send(api_client, task, key, _payload("evt-1")).status_code == 202
    res = _send(api_client, task, key, _payload("evt-2"))
    assert res.status_code == 202, res.json()
    assert res.json()["status"] == "waiting_slot"
    # 空き待ちにできる数を超えれば、今までどおり429で断る
    monkeypatch.setattr("task.limits.MAX_WAITING_RUNS", 1)
    res = _send(api_client, task, key, _payload("evt-3"))
    assert (res.status_code, res.json()["code"]) == (429, "task_run_limit")


# --- 始める ---


def test_waiting_runs_start_in_order_as_slots_free_up(task, manager):
    _limit(task, concurrent_runs_limit=1)
    first = _start(task, manager)
    second = _start(task, manager)
    third = _start(task, manager)
    assert start_waiting_runs(first.budget_id) == 0
    _finish(first)
    assert start_waiting_runs(first.budget_id) == 1
    assert _statuses(second, third) == [RunStatus.QUEUED, RunStatus.WAITING_SLOT]
    assert RunDispatch.objects.filter(run=second).exists()
    assert (
        RunEvent.objects.filter(run=second, kind=RunEventKind.STATUS).latest("pk").comment
        == "空きができたので始めます。"
    )
    # 確認待ちは同時実行数に数えない
    _finish(second, RunStatus.WAITING_USER)
    assert start_waiting_runs(first.budget_id) == 1
    assert _statuses(third) == [RunStatus.QUEUED]


def test_a_run_whose_task_is_full_is_skipped(task, manager):
    _system_limit(system_concurrent_runs=2)
    other = TaskDefinitionFactory.create(
        **notified(),
        scope=TaskScope.COMPANY,
        name="別のタスク",
        revision__prompt_template=task.current_revision.prompt_template,
        revision__inputs=INPUTS,
    )
    _limit(task, concurrent_runs_limit=1)
    running = _start(task, manager)
    blocked = _start(task, manager)  # タスクの上限で待つ
    filler = _start(other, manager)  # 計上先の2つ目
    later = _start(other, manager)  # 計上先の上限で待つ
    assert _statuses(blocked, later) == [RunStatus.WAITING_SLOT, RunStatus.WAITING_SLOT]
    _finish(filler)
    # 先に待っているRunはタスクの上限で始められないので、後のRunを始める
    assert start_waiting_runs(running.budget_id) == 1
    assert _statuses(blocked, later) == [RunStatus.WAITING_SLOT, RunStatus.QUEUED]


def test_the_budget_limit_stops_starting(task, manager):
    _system_limit(system_concurrent_runs=1)
    first = _start(task, manager)
    waiting = [_start(task, manager) for _ in range(2)]
    _finish(first)
    assert start_waiting_runs(first.budget_id) == 1
    assert _statuses(*waiting) == [RunStatus.QUEUED, RunStatus.WAITING_SLOT]


def test_leaving_the_counted_statuses_starts_waiting_runs(task, manager, django_capture_on_commit_callbacks):
    _limit(task, concurrent_runs_limit=1)
    first = _start(task, manager)
    _start(task, manager)
    with (
        mock.patch("django_q.tasks.async_task") as async_task,
        django_capture_on_commit_callbacks(execute=True),
    ):
        first.set_status(RunStatus.RUNNING)
        assert not async_task.called
        first.set_status(RunStatus.COMPLETED)
    async_task.assert_called_once_with("task.waiting.start_waiting_runs", first.budget_id)


def test_no_start_is_scheduled_without_waiting_runs(task, manager, django_capture_on_commit_callbacks):
    run = _start(task, manager)
    with (
        mock.patch("django_q.tasks.async_task") as async_task,
        django_capture_on_commit_callbacks(execute=True),
    ):
        run.set_status(RunStatus.CANCELLED)
    assert not async_task.called


def test_starting_up_to_the_limit_notifies(task, manager, django_capture_on_commit_callbacks):
    _limit(task, concurrent_runs_limit=1)
    _system_limit(system_concurrent_runs=1)
    first = _start(task, manager)
    waiting = _start(task, manager)
    TaskLimitAlert.objects.all().delete()
    BudgetAlert.objects.all().delete()
    Notification.objects.all().delete()
    _finish(first)
    with django_capture_on_commit_callbacks(execute=True):
        start_waiting_runs(waiting.budget_id)
    assert TaskLimitAlert.objects.count() == 1
    assert BudgetAlert.objects.count() == 1
    assert Notification.objects.filter(event_type=NotificationEvent.TASK_LIMIT).exists()


def test_raising_the_limit_starts_waiting_runs_on_reconcile(task, manager):
    _limit(task, concurrent_runs_limit=1)
    _start(task, manager)
    waiting = _start(task, manager)
    reconcile_waiting_runs()
    assert _statuses(waiting) == [RunStatus.WAITING_SLOT]
    _limit(task, concurrent_runs_limit=2)
    reconcile_waiting_runs()
    assert _statuses(waiting) == [RunStatus.QUEUED]


# --- 期限・停止 ---


def test_a_run_waiting_for_24_hours_fails(task, manager):
    _limit(task, concurrent_runs_limit=1)
    _start(task, manager)
    old = _start(task, manager)
    recent = _start(task, manager)
    Run.objects.filter(pk=old.pk).update(created=timezone.now() - timedelta(hours=24, seconds=1))
    reconcile_waiting_runs()
    old.refresh_from_db()
    assert (old.status, old.end_reason) == (RunStatus.FAILED, RunEndReason.WAIT_EXPIRED)
    assert "24時間待っても始められませんでした" in old.error
    assert old.finished is not None
    assert _statuses(recent) == [RunStatus.WAITING_SLOT]


def test_a_waiting_run_is_cancelled_at_once(api_client, task, manager):
    _limit(task, concurrent_runs_limit=1)
    _start(task, manager)
    run = _start(task, manager)
    api_client.force_login(manager)
    res = api_client.post(f"/api/app/v1/runs/{run.uid}/cancel/", {}, format="json")
    assert res.status_code == 200, res.data
    run.refresh_from_db()
    assert (run.status, run.end_reason) == (RunStatus.CANCELLED, RunEndReason.CANCELLED)
    assert start_waiting_runs(run.budget_id) == 0


def test_stopping_the_task_cancels_waiting_runs(task, manager):
    _limit(task, concurrent_runs_limit=1)
    _start(task, manager)
    run = _start(task, manager)
    task.stop_runs("停止しました", actor=manager)
    assert _statuses(run) == [RunStatus.CANCELLED]


# --- 受付と始める処理の食い違い（Codexの指摘） ---


def test_a_budget_with_zero_concurrency_refuses_even_when_the_task_is_full(task, manager):
    _limit(task, concurrent_runs_limit=1)
    _start(task, manager)
    _system_limit(system_concurrent_runs=0)
    with pytest.raises(CannotRun, match="同時に動かせる数の上限（0件）"):
        _start(task, manager)


def test_a_new_run_does_not_overtake_waiting_runs(task, manager, django_capture_on_commit_callbacks):
    _system_limit(system_concurrent_runs=1)
    first = _start(task, manager)
    earlier = _start(task, manager)
    _finish(first)  # 枠は空いたが、まだ空き待ちを始めていない
    with (
        mock.patch("task.dispatch.async_task") as async_task,
        django_capture_on_commit_callbacks(execute=True),
    ):
        later = _start(task, manager)
    assert later.status == RunStatus.WAITING_SLOT
    async_task.assert_called_once_with("task.waiting.start_waiting_runs", later.budget_id)
    assert start_waiting_runs(later.budget_id) == 1
    assert _statuses(earlier, later) == [RunStatus.QUEUED, RunStatus.WAITING_SLOT]


def test_a_run_waiting_for_the_budget_does_not_notify_the_task_limit(task, manager, django_capture_on_commit_callbacks):
    _limit(task, concurrent_runs_limit=2)
    _system_limit(system_concurrent_runs=1)
    _start(task, manager)
    TaskLimitAlert.objects.all().delete()
    with django_capture_on_commit_callbacks(execute=True):
        run = _start(task, manager)
    assert run.status == RunStatus.WAITING_SLOT
    assert not TaskLimitAlert.objects.exists()


def test_an_expired_run_is_not_started(task, manager):
    _limit(task, concurrent_runs_limit=1)
    first = _start(task, manager)
    old = _start(task, manager)
    Run.objects.filter(pk=old.pk).update(created=timezone.now() - timedelta(hours=25))
    _finish(first)
    assert start_waiting_runs(old.budget_id) == 0
    old.refresh_from_db()
    assert (old.status, old.end_reason) == (RunStatus.FAILED, RunEndReason.WAIT_EXPIRED)
