"""予算・実行の上限に達したこと・近づいたことの通知（design.md §9.6）。

上限に達した処理（利用量の記録、LLM呼出しの予約、Runの受付）が確定してから、計上先・月・種類ごとに1回だけ、
画面の通知を送る。受付で断ったときは受付のtransactionが巻き戻るので送らない（断られるのは達した後のため）。
通知は付随する処理なので、送れなくても元の処理を止めない
"""

import logging
from decimal import Decimal
from functools import partial

from django.db import IntegrityError, transaction

from .models import Budget, BudgetAlert, BudgetAlertKind, BudgetSettings, month_start

logger = logging.getLogger(__name__)

# 月の予算のこの割合を超えたら知らせる
WARNING_RATIO = Decimal("0.8")


def report(
    budget_id: int,
    kind: BudgetAlertKind,
    *,
    amount: Decimal | None = None,
    count: int | None = None,
    limit: Decimal | int | None = None,
) -> None:
    """今のtransactionが確定したら送る。巻き戻ったら送らない"""
    month = month_start().date()
    transaction.on_commit(partial(_send, budget_id, kind, month, amount=amount, count=count, limit=limit))


def _send(budget_id, kind, month, *, amount, count, limit) -> None:
    try:
        send(budget_id, kind, month, amount=amount, count=count, limit=limit)
    except Exception:
        logger.exception("予算の通知を送れませんでした: budget=%s kind=%s", budget_id, kind)


def send(budget_id, kind, month, *, amount=None, count=None, limit=None) -> BudgetAlert | None:
    """記録を作れたら、受け手に通知を載せる。同じ計上先・月・種類の記録がすでにあれば何もしない"""
    from delivery.models import Notification, NotificationEvent  # noqa: PLC0415  deliveryがusageをimportするため
    from stream.notifier import notify_notification  # noqa: PLC0415

    from .access import recipients  # noqa: PLC0415  taskがusageをimportするため

    if BudgetAlert.objects.filter(budget_id=budget_id, kind=kind, month=month).exists():
        return None
    try:
        with transaction.atomic():
            alert = BudgetAlert.objects.create(
                budget_id=budget_id,
                kind=kind,
                month=month,
                amount=None if amount is None else round(Decimal(amount), 2),
                count=count,
                limit=limit,
            )
            if kind == BudgetAlertKind.BUDGET_REACHED:
                # 達したことを知らせたら、後から8割の通知は送らない
                BudgetAlert.objects.get_or_create(
                    budget_id=budget_id,
                    kind=BudgetAlertKind.BUDGET_WARNING,
                    month=month,
                    defaults={"amount": alert.amount, "limit": limit},
                )
            users = recipients(alert.budget)
            Notification.objects.bulk_create(
                [
                    Notification(user=user, budget_alert=alert, event_type=NotificationEvent.BUDGET, task_name="")
                    for user in users
                ],
                ignore_conflicts=True,
            )
    except IntegrityError:
        # 同時に送った
        return None
    for user in users:
        notify_notification(user.uid)
    return alert


def after_usage(budget_id: int) -> None:
    """利用量を記録した後：今月の利用額が月の上限の8割以上・上限以上になったら知らせる"""
    budget = Budget.objects.get(pk=budget_id)
    limit = budget.limit(BudgetSettings.load())
    if not limit:
        return
    spent = budget.spent()
    if spent >= limit:
        report(budget_id, BudgetAlertKind.BUDGET_REACHED, amount=spent, limit=limit)
    elif spent >= limit * WARNING_RATIO:
        report(budget_id, BudgetAlertKind.BUDGET_WARNING, amount=spent, limit=limit)
