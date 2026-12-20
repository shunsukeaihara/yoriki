"""空き待ちのタスクの実行を始める（design.md §9.8）。

同時実行数の上限に達していたタスクの本番の実行は、受付で空き待ち（WAITING_SLOT）にする。同時実行数に数えるRunが
終わる・確認待ちになると、そのRunの計上先を確かめ（Q2。`Run.set_status()` から）、Reconcilerも1分ごとに確かめる
（上限を上げたとき、確かめそこねたとき）。計上先ごとに受け付けた順に始め、タスクの上限で始められないRunは飛ばす。
始めるときは順番待ちに移すだけで、ほかの確認はし直さない（予算は最初のLLM呼出しの予約で確かめる）。
"""

import enum
import logging

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from run.dispatch import enqueue_run
from run.models import Run, RunEndReason, RunStatus
from usage import alerts
from usage import budget as budgets
from usage.models import Budget, BudgetAlertKind, BudgetSettings

from .limits import WAITING_EXPIRES, effective_limits, production_runs, report
from .models import TaskDefinition, TaskLimitKind

logger = logging.getLogger(__name__)


class Outcome(enum.Enum):
    STARTED = enum.auto()
    GONE = enum.auto()  # もう空き待ちでない（止めた等）
    TASK_FULL = enum.auto()
    BUDGET_FULL = enum.auto()


def start_waiting_runs(budget_id: int) -> int:
    """計上先の空き待ちのRunを、空いている分だけ受け付けた順に始める。始めた数を返す。何度呼んでもよい（Q2）"""
    waiting = (
        Run.objects.filter(budget_id=budget_id, status=RunStatus.WAITING_SLOT)
        .order_by("created", "pk")
        .values_list("pk", "task_id")
    )
    started = 0
    full_tasks: set[int] = set()
    for run_id, task_id in list(waiting):
        if task_id in full_tasks:
            continue
        outcome = _start(run_id)
        if outcome == Outcome.STARTED:
            started += 1
        elif outcome == Outcome.TASK_FULL:
            full_tasks.add(task_id)
        elif outcome == Outcome.BUDGET_FULL:
            break
    return started


def _lock(run_id: int) -> tuple[Run, TaskDefinition, Budget] | None:
    """空き待ちのRunとそのタスク・計上先をロックして読む。もう空き待ちでなければ None。ロックの順序は受付と同じ
    （タスク → 計上先 → 会話 → Run）にし、同時の受付・始める処理と数え違えない"""
    row = Run.objects.filter(pk=run_id).values("task_id", "budget_id").first()
    if row is None:
        return None
    task = TaskDefinition.objects.select_for_update(of=("self",)).filter(pk=row["task_id"]).first()
    budget = Budget.objects.select_for_update().filter(pk=row["budget_id"]).first()
    run = Run.locked(run_id)
    if task is None or budget is None or run.status != RunStatus.WAITING_SLOT:
        return None
    if run.created < timezone.now() - WAITING_EXPIRES:
        # 期限を過ぎてから、Reconcilerより先に枠が空いた
        _fail(run)
        return None
    return run, task, budget


@transaction.atomic
def _start(run_id: int) -> Outcome:
    if (locked := _lock(run_id)) is None:
        return Outcome.GONE
    run, task, budget = locked
    counted = budgets.counted_statuses()
    defaults = BudgetSettings.load()
    task_limit = effective_limits(task, defaults)[1]
    task_running = 0
    if task_limit is not None:
        task_running = production_runs(task).filter(status__in=counted).count()
        if task_running >= task_limit:
            return Outcome.TASK_FULL
    budget_limit = budget.concurrent_runs_limit(defaults)
    budget_running = 0
    if budget_limit is not None:
        budget_running = Run.objects.filter(budget=budget, status__in=counted).count()
        if budget_running >= budget_limit:
            return Outcome.BUDGET_FULL
    run.set_status(RunStatus.QUEUED, comment=_("空きができたので始めます。"))
    enqueue_run(run)
    # 始めたRunで上限の数になったら知らせる（design.md §9.3・§9.6。同じ日・月の2回目からは送らない）
    if task_limit is not None and task_running + 1 == task_limit:
        report(task, TaskLimitKind.CONCURRENT_RUNS, task_limit)
    if budget_limit is not None and budget_running + 1 == budget_limit:
        alerts.report(budget.pk, BudgetAlertKind.CONCURRENT_RUNS, count=budget_limit, limit=budget_limit)
    return Outcome.STARTED


def reconcile_waiting_runs() -> None:
    """期限を過ぎた空き待ちを失敗にし、空き待ちのある計上先を確かめる。Reconcilerから1分ごとに呼ぶ"""
    threshold = timezone.now() - WAITING_EXPIRES
    expired = Run.objects.filter(status=RunStatus.WAITING_SLOT, created__lt=threshold).values_list("pk", flat=True)
    for run_id in list(expired[:100]):
        _expire(run_id)
    budget_ids = (
        Run.objects.filter(status=RunStatus.WAITING_SLOT).order_by().values_list("budget_id", flat=True).distinct()
    )
    for budget_id in list(budget_ids):
        if budget_id is not None:
            start_waiting_runs(budget_id)


@transaction.atomic
def _expire(run_id: int) -> None:
    run = Run.locked(run_id)
    if run.status == RunStatus.WAITING_SLOT:
        _fail(run)


def _fail(run: Run) -> None:
    run.set_status(
        RunStatus.FAILED,
        end_reason=RunEndReason.WAIT_EXPIRED,
        error=_("同時に動かせる数の上限のため、24時間待っても始められませんでした。"),
    )
