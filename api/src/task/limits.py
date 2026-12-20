"""タスク単位の上限（design.md §9.3）：1時間あたりの実行回数と同時実行数。タスクの値が空なら基盤の既定に従い、
既定も空なら無制限。0なら本番の実行を受け付けない。受け付けたRunで上限の数になったら、タスクを管理できる人へ
画面の通知で知らせる（タスク・種類・日ごとに1回）"""

import logging
from datetime import date, timedelta
from functools import partial

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from delivery.models import Notification, NotificationEvent
from run.models import Run, RunLaunch, RunStatus, RunTrigger
from stream.notifier import notify_notification
from usage import budget as budgets
from usage.models import BudgetSettings

from .errors import RunLimitReached
from .models import SCOPE_PERMISSIONS, TaskDefinition, TaskLimitAlert, TaskLimitKind, TaskScope, can_manage

logger = logging.getLogger(__name__)

# 1つのタスクで空き待ちにできる本番の実行の数と、待てる時間（design.md §9.8）
MAX_WAITING_RUNS = 100
WAITING_EXPIRES = timedelta(hours=24)
WAITING_COMMENT = gettext_lazy("同時に動かせる数の上限に達しているため、空きを待っています。")

# 候補はDjango標準の形（Group・本人・superuser）で探し、所属は can_manage() で判定する（delivery/in_app.py と同じ）
PERMISSION_BACKEND = "utils.backends.PasswordBackend"


def production_runs(task: TaskDefinition):
    """タスクの本番の実行（入口・手動実行・チャットからの起動）。修正チャットの中の実行は入れない"""
    return Run.objects.filter(task=task, trigger=RunTrigger.TASK).exclude(launch=RunLaunch.FIX)


def effective_limits(task: TaskDefinition, defaults: BudgetSettings | None = None) -> tuple[int | None, int | None]:
    """（1時間あたりの実行回数、同時実行数）の上限。タスクの値が空なら基盤の既定"""
    defaults = defaults or BudgetSettings.load()
    hourly = task.hourly_runs_limit if task.hourly_runs_limit is not None else defaults.task_hourly_runs
    concurrent = task.concurrent_runs_limit if task.concurrent_runs_limit is not None else defaults.task_concurrent_runs
    return hourly, concurrent


def check_run_limits(task: TaskDefinition, *, notify: bool = True, wait: bool = False) -> bool:
    """本番の実行を1つ受け付けると上限を超えるなら RunLimitReached。受け付けて上限の数になるなら、受付が確定した後に
    知らせる（`notify` が偽なら知らせない。受け付けずに試すとき）。受付はタスクの行をロックしてから呼ぶので、
    同じタスクを同時に受け付けても上限を超えない。

    `wait` が真なら、同時実行数の上限に達しているときは断らずに真を返す（空き待ちにする。design.md §9.8）。そのときは
    同時実行数の通知を送らない（計上先の上限で空き待ちになるかもしれないので、呼び出し側が始めると決まってから
    `report_concurrent()` で送る）"""
    hourly, concurrent = effective_limits(task)
    if hourly == 0 or concurrent == 0:
        raise RunLimitReached(_("このタスクは、実行を受け付けない設定になっています。"))
    if hourly is not None:
        count = production_runs(task).filter(created__gt=timezone.now() - timedelta(hours=1)).count()
        if count >= hourly:
            raise RunLimitReached(
                _(
                    "このタスクの1時間あたりの実行回数の上限（%(limit)s回）に達しました。しばらくしてから試してください。"
                )
                % {"limit": hourly}
            )
        if notify and count + 1 == hourly:
            report(task, TaskLimitKind.HOURLY_RUNS, hourly)
    if concurrent is not None:
        running = production_runs(task).filter(status__in=budgets.counted_statuses()).count()
        if running >= concurrent:
            if wait:
                return True
            raise RunLimitReached(
                _(
                    "このタスクで同時に動かせる数の上限（%(limit)s件）に達しています。"
                    "動いている実行が終わってから、もう一度試してください。"
                )
                % {"limit": concurrent}
            )
        if notify and not wait and running + 1 == concurrent:
            report(task, TaskLimitKind.CONCURRENT_RUNS, concurrent)
    return False


def report_concurrent(task: TaskDefinition) -> None:
    """本番の実行を1つ始めて同時実行数の上限の数になるなら、受付が確定した後に知らせる（タスクの行のロックの中で呼ぶ）"""
    concurrent = effective_limits(task)[1]
    if concurrent and production_runs(task).filter(status__in=budgets.counted_statuses()).count() + 1 == concurrent:
        report(task, TaskLimitKind.CONCURRENT_RUNS, concurrent)


def check_waiting(task: TaskDefinition) -> None:
    """空き待ちにできる数を超えるなら RunLimitReached（入口は429。design.md §9.8）"""
    if production_runs(task).filter(status=RunStatus.WAITING_SLOT).count() >= MAX_WAITING_RUNS:
        raise RunLimitReached(
            _("このタスクで空きを待っている実行が上限（%(limit)s件）に達しています。しばらくしてから試してください。")
            % {"limit": MAX_WAITING_RUNS}
        )


def report(task: TaskDefinition, kind: TaskLimitKind, limit: int) -> None:
    """今のtransactionが確定したら送る。巻き戻ったら（受付で断った）送らない"""
    day = timezone.localdate()
    transaction.on_commit(partial(_send, task.pk, kind, day, limit))


def _send(task_id: int, kind: TaskLimitKind, day: date, limit: int) -> None:
    # 通知は付随する処理なので、送れなくても受付を止めない
    try:
        send(task_id, kind, day, limit)
    except Exception:
        logger.exception("タスクの上限の通知を送れませんでした: task=%s kind=%s", task_id, kind)


def managers(task: TaskDefinition) -> list:
    """タスクを今管理できる人（個人のタスクは本人）。システム用のユーザーには送らない"""
    users = get_user_model().objects.filter(is_active=True, is_system=False)
    if task.scope == TaskScope.PERSONAL:
        candidates = users.filter(pk=task.owner_id)
    else:
        perm = SCOPE_PERMISSIONS[TaskScope(task.scope)].perm
        candidates = users.filter(pk__in=get_user_model().objects.with_perm(perm, backend=PERMISSION_BACKEND))
    return [
        user
        for user in candidates.order_by("pk")
        if can_manage(user, task.scope, owner_id=task.owner_id, department_id=task.department_id)
    ]


def message(kind: TaskLimitKind, limit: int) -> str:
    if kind == TaskLimitKind.HOURLY_RUNS:
        return _(
            "1時間あたりの実行回数の上限（%(limit)s回）に達しました。しばらくの間、新しい実行（入口からの起動を含む）を"
            "受け付けません。"
        ) % {"limit": limit}
    return _(
        "同時実行数の上限（%(limit)s件）に達しました。動いている実行が終わるまで、新しい実行（入口からの起動を含む）を"
        "受け付けません。"
    ) % {"limit": limit}


def send(task_id: int, kind: TaskLimitKind, day: date, limit: int) -> TaskLimitAlert | None:
    """記録を作れたら、タスクを管理できる人に通知を載せる。同じタスク・種類・日の記録がすでにあれば何もしない"""
    if TaskLimitAlert.objects.filter(task_id=task_id, kind=kind, day=day).exists():
        return None
    task = TaskDefinition.objects.get(pk=task_id)
    try:
        with transaction.atomic():
            alert = TaskLimitAlert.objects.create(task=task, kind=kind, day=day, limit=limit)
            users = managers(task)
            Notification.objects.bulk_create(
                [
                    Notification(
                        user=user,
                        task=task,
                        event_type=NotificationEvent.TASK_LIMIT,
                        task_name=task.name,
                        message=message(kind, limit),
                    )
                    for user in users
                ]
            )
    except IntegrityError:
        # 同時に送った
        return None
    for user in users:
        notify_notification(user.uid)
    return alert
