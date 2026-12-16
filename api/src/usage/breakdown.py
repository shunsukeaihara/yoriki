"""利用量の内訳（design.md §9.7）。月ごとに、計上先の人ごと・タスクごとと、自分の利用の会話ごと・タスクごとを数える。

金額はUsageLedgerの金額、実行回数はその月に受け付けたRunの数（§9.2と同じ数え方）。タスクごとの内訳では、部門・全社・
システムのタスクのRun（修正チャットの中のものを含む）はタスクごとに出し、ほかは種類でまとめる（会話の題名と個人の
タスクの名前は出さない）
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db.models import Count, F, Min, QuerySet, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import UsageLedger, month_start

MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")


class Category:
    """タスクごと・自分の利用の内訳の分け方"""

    TASK = "task"
    PERSONAL_TASK = "personal_task"
    CONVERSATION = "conversation"
    EVALUATION = "evaluation"
    DELETED = "deleted"

    choices = (
        (TASK, _("タスク")),
        (PERSONAL_TASK, _("個人のタスク")),
        (CONVERSATION, _("会話")),
        (EVALUATION, _("Draftの評価")),
        (DELETED, _("削除した会話")),
    )


CATEGORY_CHOICES = Category.choices


def parse_month(value: str | None) -> date | None:
    """`YYYY-MM` を月の初日にする。空なら今月、読めなければNone"""
    if not value:
        return month_start().date()
    m = MONTH_RE.match(value)
    if m is None:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if not 1 <= month <= 12 or year < 2000:
        return None
    return date(year, month, 1)


def month_range(month: date) -> tuple[datetime, datetime]:
    """組織のタイムゾーンでの月の始まりと、次の月の始まり"""
    tz = timezone.get_current_timezone()
    start = datetime(month.year, month.month, 1, tzinfo=tz)
    following = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    end = datetime(following.year, following.month, 1, tzinfo=tz)
    return start, end


def available_months() -> list[date]:
    """選べる月：今月と、利用量・Runの記録のある最初の月から先月まで（新しい順）"""
    from run.models import Run  # noqa: PLC0415  runがusageをimportするため

    current = month_start().date()
    firsts = [
        UsageLedger.objects.aggregate(m=Min("created"))["m"],
        Run.objects.aggregate(m=Min("created"))["m"],
    ]
    earliest = min((timezone.localtime(d).date().replace(day=1) for d in firsts if d is not None), default=current)
    months = []
    month = current
    while month >= earliest:
        months.append(month)
        month = date(month.year - (month.month == 1), (month.month - 2) % 12 + 1, 1)
    return months


@dataclass
class Row:
    spent: Decimal = Decimal(0)
    runs: int = 0


@dataclass
class Breakdown:
    spent: Decimal = Decimal(0)
    runs: int = 0
    rows: dict = field(default_factory=lambda: defaultdict(Row))


def _task_annotations(prefix: str) -> dict:
    """Runのタスク（修正チャットの中のタスクの編集のRunは、会話のタスク）と、その範囲"""
    return {
        "task_ref": Coalesce(f"{prefix}task", f"{prefix}conversation__task"),
        "scope_ref": Coalesce(f"{prefix}task_scope", f"{prefix}conversation__task__scope"),
        "kind_ref": F(f"{prefix}kind"),
    }


def _category(row: dict, *, deleted: bool) -> tuple[str, int | None]:
    from run.models import RunKind  # noqa: PLC0415
    from task.models import TaskScope  # noqa: PLC0415

    if deleted:
        return Category.DELETED, None
    if row["task_ref"] is not None:
        if row["scope_ref"] == TaskScope.PERSONAL:
            return Category.PERSONAL_TASK, row["task_ref"]
        return Category.TASK, row["task_ref"]
    if row["kind_ref"] == RunKind.EVALUATION:
        return Category.EVALUATION, None
    return Category.CONVERSATION, None


def _add(target: Breakdown, key, spent=None, runs=None) -> None:
    row = target.rows[key]
    if spent is not None:
        row.spent += spent
        target.spent += spent
    if runs is not None:
        row.runs += runs
        target.runs += runs


def _ledgers(start, end) -> QuerySet:
    return UsageLedger.objects.filter(created__gte=start, created__lt=end)


def _runs(start, end) -> QuerySet:
    from run.models import Run  # noqa: PLC0415

    return Run.objects.filter(created__gte=start, created__lt=end)


def by_person(budget_ids, month: date) -> dict[int, Breakdown]:
    """計上先ごとの人ごと（Runの実行主体。UsageLedgerの持ち主）。計上先をまとめて1回ずつ集計する。
    値の行のキーはユーザーのID"""
    start, end = month_range(month)
    results: dict[int, Breakdown] = defaultdict(Breakdown)
    ledgers = _ledgers(start, end).filter(budget__in=budget_ids).values("budget", "owner").annotate(t=Sum("cost"))
    for row in ledgers:
        _add(results[row["budget"]], row["owner"], spent=row["t"])
    runs = _runs(start, end).filter(budget__in=budget_ids).values("budget", "owner").annotate(n=Count("pk"))
    for row in runs:
        _add(results[row["budget"]], row["owner"], runs=row["n"])
    return results


def by_task(budget_ids, month: date) -> dict[int, Breakdown]:
    """計上先ごとのタスクごと。値の行のキーは（分け方、タスクのID）。タスクでない分け方ではタスクのIDは空"""
    start, end = month_range(month)
    results: dict[int, Breakdown] = defaultdict(Breakdown)
    ledgers = (
        _ledgers(start, end)
        .filter(budget__in=budget_ids)
        .annotate(**_task_annotations("run__"))
        .values("budget", "task_ref", "scope_ref", "kind_ref")
        .annotate(t=Sum("cost"))
    )
    for row in ledgers:
        # UsageLedgerのRunが空なら、物理削除したagentセッションのもの（Runの種類も空になる）
        _add(results[row["budget"]], _category(row, deleted=row["kind_ref"] is None), spent=row["t"])
    runs = (
        _runs(start, end)
        .filter(budget__in=budget_ids)
        .annotate(**_task_annotations(""))
        .values("budget", "task_ref", "scope_ref", "kind_ref")
        .annotate(n=Count("pk"))
    )
    for row in runs:
        _add(results[row["budget"]], _category(row, deleted=False), runs=row["n"])
    return results


def for_user(user, month: date) -> Breakdown:
    """自分の利用：計上先をまたいで、自分が実行主体のRunを会話ごと・タスクごとに数える。
    キーは（分け方、会話またはタスクのID）。評価・削除した会話ではIDは空"""
    start, end = month_range(month)
    result = Breakdown()

    def key(row, *, deleted):
        category, task = _category(row, deleted=deleted)
        if category in (Category.TASK, Category.PERSONAL_TASK):
            return Category.TASK, task
        if category == Category.CONVERSATION:
            return category, row["conversation_ref"]
        return category, None

    ledgers = (
        _ledgers(start, end)
        .filter(owner=user)
        .annotate(**_task_annotations("run__"), conversation_ref=F("run__conversation"))
        .values("task_ref", "scope_ref", "kind_ref", "conversation_ref")
        .annotate(t=Sum("cost"))
    )
    for row in ledgers:
        _add(result, key(row, deleted=row["kind_ref"] is None), spent=row["t"])
    runs = (
        _runs(start, end)
        .filter(owner=user)
        .annotate(**_task_annotations(""), conversation_ref=F("conversation"))
        .values("task_ref", "scope_ref", "kind_ref", "conversation_ref")
        .annotate(n=Count("pk"))
    )
    for row in runs:
        _add(result, key(row, deleted=False), runs=row["n"])
    return result


def users_by_id(ids) -> dict:
    return {u.pk: u for u in get_user_model().objects.filter(pk__in=list(ids))}


def tasks_by_id(ids) -> dict:
    from task.models import TaskDefinition  # noqa: PLC0415

    return {t.pk: t for t in TaskDefinition.objects.filter(pk__in=[i for i in ids if i is not None])}


def conversations_by_id(ids) -> dict:
    from conversation.models import Conversation  # noqa: PLC0415

    return {c.pk: c for c in Conversation.objects.filter(pk__in=[i for i in ids if i is not None])}
