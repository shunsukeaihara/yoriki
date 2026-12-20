"""予算の計上先の決定と、LLM呼出しごとの予約・精算（design.md §9.1・§9.4、harness.md §10.6）"""

from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Sum
from django.utils.translation import gettext as _

from user.models import Department

from . import alerts
from .models import Budget, BudgetAlertKind, BudgetReservation, BudgetSettings, UsageLedger, month_start

# 残りがこの割合を切ったらモデルに知らせる（harness.md §10.6）
LOW_RATIO = Decimal("0.2")


class BudgetUnavailable(Exception):
    """計上先を決められないか、残額がない。受付で断る理由として利用者に見せる"""


class BudgetExhausted(Exception):
    """LLM呼出しの予約ができない"""


class RunCostExhausted(BudgetExhausted):
    """Runごとの金額の上限に達していて、LLM呼出しの予約ができない（design.md §9.4）"""


def for_member(user, department: Department | None) -> Budget:
    """会話・個人タスクの計上先。選んだ部門に今も所属していればその部門、選んでいなければ所属が1つならその部門、
    所属がなければシステムの枠"""
    joined = list(Department.objects.joined_by(user))
    if department is not None:
        if department not in joined:
            raise BudgetUnavailable(
                _("予算を計上する部門「%(name)s」に所属していません。計上する部門を選び直してください。")
                % {"name": department.name}
            )
        return Budget.for_department(department)
    if not joined:
        return Budget.system()
    if len(joined) == 1:
        return Budget.for_department(joined[0])
    raise BudgetUnavailable(_("予算を計上する部門を選んでください。"))


def default_department(user) -> Department | None:
    """所属が1つなら、その部門（会話・個人タスクを作るときに計上する部門として入れる）"""
    joined = list(Department.objects.joined_by(user)[:2])
    return joined[0] if len(joined) == 1 else None


def for_task(task) -> Budget:
    from task.models import TaskScope  # noqa: PLC0415  taskがusageをimportするため

    if task.scope == TaskScope.PERSONAL:
        return for_member(task.owner, task.budget_department)
    if task.scope == TaskScope.DEPARTMENT:
        return Budget.for_department(task.department)
    return Budget.system()


def for_conversation(conversation) -> Budget:
    if conversation.task_id is not None:
        # 修正チャットの中のRunは、タスクと同じ計上先
        return for_task(conversation.task)
    return for_member(conversation.owner, conversation.budget_department)


def for_skill(skill, user, department: Department | None) -> Budget:
    """Draftの評価の計上先。部門のSkillはその部門、全社・システムのSkillはシステムの枠、個人のSkillは依頼した人の部門"""
    from skill.models import SkillScope  # noqa: PLC0415  skillのアプリがusageをimportしうるため

    if skill.scope == SkillScope.PERSONAL:
        return for_member(user, department)
    if skill.scope == SkillScope.DEPARTMENT:
        return Budget.for_department(skill.department)
    return Budget.system()


def counted_statuses() -> list[int]:
    """同時実行数に数えるRunの状態。確認待ち・空き待ちは数えない（design.md §9.2・§9.8）"""
    from run.models import CONCURRENT_STATUSES  # noqa: PLC0415  runがusageをimportするため

    return list(CONCURRENT_STATUSES)


def check(budget: Budget, *, runs: int = 1, lock: bool = True) -> Budget:
    """受付の確認：今月の残額がないか、`runs` 個のRunを受け付けると月の実行回数・同時実行数の上限を超えるなら断る。

    Runを作るtransactionの中で呼ぶ。実行回数・同時実行数の上限がある計上先は、行をロックしてから数えるので、
    同時に受け付けても上限を超えない（design.md §9.2）。`lock` が偽なら読むだけ（受付と同じ判定を見せるとき）"""
    _check(budget, runs=runs, lock=lock, wait=False)
    return budget


def check_waitable(budget: Budget, *, lock: bool = True, waiting: bool = False) -> bool:
    """空き待ちにできるRun（タスクの本番の実行）の受付の確認（design.md §9.8）。`check()` と同じだが、同時実行数の上限に
    達しているときは断らずに真を返す（空き待ちにする）。`waiting` が真（ほかの理由で空き待ちにすると決まっている）なら、
    同時実行数は数えずに真を返す（同時実行数に数えないので、上限に達した通知も送らない）。上限が0（その計上先では
    使わせない）なら、どちらでも断る"""
    return _check(budget, runs=1, lock=lock, wait=True, waiting=waiting)


def _check(budget: Budget, *, runs: int, lock: bool, wait: bool, waiting: bool = False) -> bool:
    from run.models import Run  # noqa: PLC0415  runがusageをimportするため

    defaults = BudgetSettings.load()
    remaining = budget.remaining(defaults)
    if remaining is not None and remaining <= 0:
        raise BudgetUnavailable(
            _("「%(name)s」の今月の予算を使い切りました。予算の管理者に問い合わせてください。") % {"name": budget}
        )
    monthly = budget.monthly_runs_limit(defaults)
    concurrent_limit = budget.concurrent_runs_limit(defaults)
    if monthly is None and concurrent_limit is None:
        return waiting
    if lock:
        Budget.objects.select_for_update().get(pk=budget.pk)
    if monthly is not None:
        count = Run.objects.filter(budget=budget, created__gte=month_start()).count()
        if count + runs > monthly:
            raise BudgetUnavailable(
                _("「%(name)s」の今月の実行回数の上限（%(limit)s回）に達しました。予算の管理者に問い合わせてください。")
                % {"name": budget, "limit": monthly}
            )
        if lock and count + runs == monthly:
            # 受け付けたRunで上限に達した。受付が確定したら知らせる（design.md §9.6）
            alerts.report(budget.pk, BudgetAlertKind.MONTHLY_RUNS, count=monthly, limit=monthly)
    if concurrent_limit is not None:
        if wait and waiting and concurrent_limit > 0:
            return True
        count = Run.objects.filter(budget=budget, status__in=counted_statuses()).count()
        if count + runs > concurrent_limit:
            if wait and concurrent_limit > 0:
                return True
            raise BudgetUnavailable(
                _(
                    "「%(name)s」で同時に動かせる数の上限（%(limit)s件）に達しています。"
                    "動いている作業が終わってから、もう一度試してください。"
                )
                % {"name": budget, "limit": concurrent_limit}
            )
        if lock and count + runs == concurrent_limit:
            alerts.report(budget.pk, BudgetAlertKind.CONCURRENT_RUNS, count=concurrent_limit, limit=concurrent_limit)
    return False


def run_cost_limit(run, defaults: BudgetSettings | None = None, *, cached: bool = False) -> Decimal | None:
    """Runごとの金額の上限（design.md §9.4）。計上先の上限（部門の上書き、なければ既定）に、タスクのRunならタスクの
    上書きを重ねる。タスクの上書きは計上先の上限より大きくできない（小さい方を使う）。無制限ならNone。

    呼出しのたびに今の設定を読む（動いているRunの `run.budget`・`run.task` は古いままなので、DBから読み直す）。
    `cached` なら、読み込み済みの計上先とタスクを使う（一覧の表示）"""
    defaults = defaults or BudgetSettings.load()
    if cached:
        budget = run.budget
        task = run.task.run_cost_limit if run.task_id is not None else None
    else:
        budget = Budget.objects.get(pk=run.budget_id)
        task_model = run._meta.get_field("task").related_model
        task = (
            task_model.objects.filter(pk=run.task_id).values_list("run_cost_limit", flat=True).first()
            if run.task_id is not None
            else None
        )
    base = budget.run_cost_limit_value(defaults)
    if task is None:
        return base
    return task if base is None else min(task, base)


def run_remaining(run, defaults: BudgetSettings | None = None) -> Decimal | None:
    """そのRunで使える残額（Runごとの上限 −（そのRunの利用額＋そのRunの有効な予約））。無制限ならNone。
    サブエージェント・圧縮・評価の判定の呼出しも、同じRunに記録されている（design.md §9.4）"""
    limit = run_cost_limit(run, defaults)
    if limit is None:
        return None
    spent = UsageLedger.objects.filter(run=run).aggregate(t=Sum("cost"))["t"] or Decimal(0)
    reserved = BudgetReservation.objects.active().filter(run=run).aggregate(t=Sum("amount"))["t"] or Decimal(0)
    return limit - spent - reserved


def reserve(run, attempt, amount: Decimal, *, margin: Decimal = Decimal(0)) -> BudgetReservation | None:
    """計上先の行をロックし、計上先の残額とRunの残額が予約額＋余裕（まとめの1回分）以上なら予約する。どちらも
    無制限なら予約しない。同じRunの親とサブエージェントも同じ行をロックするので、Runごとの上限も超えない。
    `attempt` がNoneなら、Runが終わった後の呼出し（評価の判定）の予約"""
    with transaction.atomic():
        budget = Budget.objects.select_for_update().get(pk=run.budget_id)
        defaults = BudgetSettings.load()
        remaining = budget.remaining(defaults)
        run_left = run_remaining(run, defaults)
        if remaining is None and run_left is None:
            return None
        # 両方に達しているときは、月間予算を理由にする
        if remaining is not None and remaining < amount + margin:
            failure: type[BudgetExhausted] = BudgetExhausted
        elif run_left is not None and run_left < amount + margin:
            failure = RunCostExhausted
        else:
            return BudgetReservation.objects.create(budget=budget, run=run, attempt=attempt, amount=amount)
    # 予約できなかったことを知らせる（design.md §9.6）。巻き戻すtransactionの外で登録する
    if failure is RunCostExhausted:
        # 利用額はそのRunのもの（月の利用額ではない）
        spent = UsageLedger.objects.filter(run=run).aggregate(t=Sum("cost"))["t"] or Decimal(0)
        alerts.report(budget.pk, BudgetAlertKind.RUN_COST, amount=spent, limit=run_cost_limit(run, defaults))
    else:
        alerts.report(budget.pk, BudgetAlertKind.BUDGET_REACHED, amount=budget.spent(), limit=budget.limit(defaults))
    raise failure()


def settle(reservation: BudgetReservation | None) -> None:
    """応答の利用量を記録したら予約を消す"""
    if reservation is not None:
        BudgetReservation.objects.filter(pk=reservation.pk).delete()


def is_low(budget: Budget) -> bool:
    """残りが上限の2割を切った"""
    defaults = BudgetSettings.load()
    limit = budget.limit(defaults)
    if not limit:
        return False
    remaining = budget.remaining(defaults)
    return remaining is not None and remaining < limit * LOW_RATIO


def run_is_low(run) -> bool:
    """Runごとの上限の残りが2割を切った"""
    defaults = BudgetSettings.load()
    limit = run_cost_limit(run, defaults)
    if not limit:
        return False
    remaining = run_remaining(run, defaults)
    return remaining is not None and remaining < limit * LOW_RATIO


def run_cost_error(run) -> str:
    """Runごとの金額の上限で止めたときに、利用者に見せる理由"""
    limit = run_cost_limit(run)
    if limit is None:
        return _("1回の実行で使える金額の上限に達したので、作業を止めました。")
    return _("1回の実行で使える金額の上限（%(limit)s米ドル）に達したので、作業を止めました。") % {"limit": limit}


@dataclass(frozen=True)
class BudgetStatus:
    """計上先の今月の利用額・上限・残額と、今月の実行回数・今の同時実行数とその上限（一覧の表示用）"""

    limit: Decimal | None
    spent: Decimal
    remaining: Decimal | None
    monthly_runs: int = 0
    monthly_runs_limit: int | None = None
    concurrent_runs: int = 0
    concurrent_runs_limit: int | None = None


class MonthUsage:
    """計上先ごとの今月の利用額・有効な予約の合計・実行回数・同時実行数を、1回ずつの集計で読む（一覧の表示用）"""

    def __init__(self):
        from run.models import Run  # noqa: PLC0415  runがusageをimportするため

        self.monthly_runs = {
            row["budget"]: row["n"]
            for row in Run.objects.filter(created__gte=month_start()).values("budget").annotate(n=Count("pk"))
        }
        self.concurrent_runs = {
            row["budget"]: row["n"]
            for row in Run.objects.filter(status__in=counted_statuses()).values("budget").annotate(n=Count("pk"))
        }
        self.defaults = BudgetSettings.load()
        self.spent = {
            row["budget"]: row["t"]
            for row in UsageLedger.objects.filter(created__gte=month_start()).values("budget").annotate(t=Sum("cost"))
        }
        self.reserved = {
            row["budget"]: row["t"]
            for row in BudgetReservation.objects.active().values("budget").annotate(t=Sum("amount"))
        }

    def status(self, budget: Budget | None) -> BudgetStatus:
        """`budget` がNoneなら、まだ行のない部門（計上したことも、上限を上書きしたこともない）"""
        if budget is None:
            limit = self.defaults.department_monthly_limit
            return BudgetStatus(
                limit=limit,
                spent=Decimal(0),
                remaining=limit,
                monthly_runs_limit=self.defaults.department_monthly_runs,
                concurrent_runs_limit=self.defaults.department_concurrent_runs,
            )
        limit = budget.limit(self.defaults)
        spent = self.spent.get(budget.pk, Decimal(0))
        remaining = None if limit is None else limit - spent - self.reserved.get(budget.pk, Decimal(0))
        return BudgetStatus(
            limit=limit,
            spent=spent,
            remaining=remaining,
            monthly_runs=self.monthly_runs.get(budget.pk, 0),
            monthly_runs_limit=budget.monthly_runs_limit(self.defaults),
            concurrent_runs=self.concurrent_runs.get(budget.pk, 0),
            concurrent_runs_limit=budget.concurrent_runs_limit(self.defaults),
        )
