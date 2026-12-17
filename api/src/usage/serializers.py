from decimal import Decimal
from typing import Any

from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from user.models import Department
from user.serializers import MinimumDepartmentSerializer, MinimumUserSerializer
from utils.serializers import ReadOnlyModelSerializer

from . import breakdown
from .breakdown import Category
from .budget import BudgetStatus, MonthUsage
from .models import Budget, BudgetAlert, BudgetAlertKind, BudgetKind, BudgetSettings


def limit_field(help_text) -> serializers.DecimalField:
    return serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal(0), allow_null=True, help_text=help_text
    )


def count_field(help_text, min_value: int = 0) -> serializers.IntegerField:
    return serializers.IntegerField(min_value=min_value, max_value=2147483647, allow_null=True, help_text=help_text)


def run_cost_field(help_text) -> serializers.DecimalField:
    return serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0.01"), allow_null=True, help_text=help_text
    )


class BudgetStatusSerializer(serializers.Serializer):
    """今月の利用額・上限・残額（米ドル）と、今月の実行回数・今の同時実行数。上限が空なら無制限"""

    limit = serializers.DecimalField(max_digits=14, decimal_places=2, allow_null=True, read_only=True)
    spent = serializers.DecimalField(max_digits=16, decimal_places=4, read_only=True)
    remaining = serializers.DecimalField(
        max_digits=16,
        decimal_places=4,
        allow_null=True,
        read_only=True,
        help_text=_("上限 −（利用額＋動いているLLM呼出しの予約）。無制限なら空"),
    )
    monthly_runs = serializers.IntegerField(read_only=True, help_text=_("今月に受け付けたRunの数"))
    monthly_runs_limit = serializers.IntegerField(read_only=True, allow_null=True)
    concurrent_runs = serializers.IntegerField(read_only=True, help_text=_("確認待ち以外の、終わっていないRunの数"))
    concurrent_runs_limit = serializers.IntegerField(read_only=True, allow_null=True)


def _status(serializer, budget: Budget | None) -> dict[str, Any]:
    usage: MonthUsage = serializer.context.setdefault("month_usage", MonthUsage())
    return dict(BudgetStatusSerializer(usage.status(budget)).data)


class BudgetSettingsSerializer(serializers.ModelSerializer):
    """既定の上限（design.md §9.1・§9.2・§9.4）。空なら無制限"""

    department_monthly_limit = limit_field(_("部門の月の上限（米ドル）。部門ごとに上書きできる"))
    system_monthly_limit = limit_field(
        _("システムの枠の月の上限（米ドル）。全社・システムのタスクと、所属のない人の利用")
    )
    department_monthly_runs = count_field(_("部門の月の実行回数の上限。部門ごとに上書きできる"))
    system_monthly_runs = count_field(_("システムの枠の月の実行回数の上限"))
    department_concurrent_runs = count_field(_("部門の同時実行数の上限。部門ごとに上書きできる"))
    system_concurrent_runs = count_field(_("システムの枠の同時実行数の上限"))
    run_cost_limit = run_cost_field(
        _(
            "1回の実行（会話の発言1回、タスクの実行1回等）のLLMの利用額の上限（米ドル）。部門・タスクごとに上書きできる。"
            "空なら無制限"
        )
    )
    task_hourly_runs = count_field(
        _("タスクの1時間あたりの実行回数の上限の既定。タスクで値を決めていなければこれに従う。空なら無制限"),
        min_value=1,
    )
    task_concurrent_runs = count_field(
        _("タスクの同時実行数の上限の既定。タスクで値を決めていなければこれに従う。空なら無制限"), min_value=1
    )
    system = serializers.SerializerMethodField(help_text=_("システムの枠の今月の利用額・上限・残額"))

    class Meta:
        model = BudgetSettings
        fields = [
            "department_monthly_limit",
            "system_monthly_limit",
            "department_monthly_runs",
            "system_monthly_runs",
            "department_concurrent_runs",
            "system_concurrent_runs",
            "run_cost_limit",
            "task_hourly_runs",
            "task_concurrent_runs",
            "system",
            "updated",
        ]
        read_only_fields = ["updated"]

    @extend_schema_field(BudgetStatusSerializer)
    def get_system(self, obj: BudgetSettings) -> dict[str, Any]:
        return _status(self, Budget.system())


class DepartmentBudgetSerializer(serializers.Serializer):
    """部門の予算。上限の上書きだけを変えられる。部門は予算の行の上書き（`OVERRIDES`）を注釈して渡す"""

    OVERRIDES = ("monthly_limit", "monthly_runs", "concurrent_runs", "run_cost_limit")

    id = serializers.CharField(source="uid", read_only=True)
    name = serializers.CharField(read_only=True)
    monthly_limit = limit_field(_("上限の上書き（米ドル）。空なら既定に従い、0ならこの部門では使わせない"))
    monthly_runs = count_field(_("月の実行回数の上限の上書き。空なら既定に従い、0ならこの部門では使わせない"))
    concurrent_runs = count_field(_("同時実行数の上限の上書き。空なら既定に従い、0ならこの部門では使わせない"))
    run_cost_limit = run_cost_field(
        _("1回の実行の利用額の上限の上書き（米ドル）。空なら既定に従う。既定より大きくもできる")
    )
    status = serializers.SerializerMethodField(help_text=_("今月の利用額・上限・残額"))

    @extend_schema_field(BudgetStatusSerializer)
    def get_status(self, obj: Department) -> dict[str, Any]:
        return _status(self, department_budget(obj))

    def update(self, instance: Department, validated_data) -> Department:
        budget = Budget.for_department(instance)
        fields = [name for name in self.OVERRIDES if name in validated_data]
        for name in fields:
            setattr(budget, name, validated_data[name])
        budget.save(update_fields=[*fields, "updated"])
        instance.budget = budget
        for name in self.OVERRIDES:
            setattr(instance, name, getattr(budget, name))
        return instance

    def create(self, validated_data):
        raise NotImplementedError("部門の予算は作らない（部門の行を使う）")


def department_budget(department: Department) -> Budget | None:
    try:
        return department.budget
    except Budget.DoesNotExist:
        return None


class MyBudgetSerializer(serializers.Serializer):
    """利用者が見られる予算（所属している部門・管理できる部門・システムの枠）"""

    kind = serializers.ChoiceField(choices=BudgetKind.choices, read_only=True)
    department = MinimumDepartmentSerializer(read_only=True, allow_null=True)
    joined = serializers.BooleanField(read_only=True, help_text=_("所属している部門（会話の計上先に選べる）"))
    status = BudgetStatusSerializer(read_only=True)

    @staticmethod
    def entry(kind: BudgetKind, department: Department | None, status: BudgetStatus, *, joined: bool = False):
        return {"kind": kind, "department": department, "joined": joined, "status": status}


class BudgetRefSerializer(serializers.Serializer):
    """計上先（部門かシステムの枠）"""

    kind = serializers.ChoiceField(choices=BudgetKind.choices, read_only=True)
    department = MinimumDepartmentSerializer(read_only=True, allow_null=True)


class BudgetAlertSerializer(ReadOnlyModelSerializer):
    """予算の通知の中身（design.md §9.6）。金額の種類は `amount`、数の種類は `count` に送ったときの値がある"""

    kind = serializers.ChoiceField(choices=BudgetAlertKind.choices, read_only=True)
    kind_display = serializers.CharField(source="get_kind_display", read_only=True)
    budget = BudgetRefSerializer(read_only=True)
    month = serializers.DateField(read_only=True, help_text=_("月の初日"))
    in_usage = serializers.SerializerMethodField(
        help_text=_("業務画面の「利用量」でこの計上先を見られる（偽なら、予算の管理者として管理画面で見る）")
    )

    class Meta:
        model = BudgetAlert
        fields = ["kind", "kind_display", "budget", "month", "amount", "count", "limit", "in_usage"]

    def get_in_usage(self, obj: BudgetAlert) -> bool:
        from .access import visible_budgets  # noqa: PLC0415  taskがusageをimportするため

        request = self.context.get("request")
        if request is None:
            return False
        # 一覧では通知ごとに判定し直さないよう、いちばん外側のserializerに持たせる
        root = self.root
        visible = getattr(root, "_visible_budget_ids", None)
        if visible is None:
            visible = set(visible_budgets(request.user).values_list("pk", flat=True))
            root._visible_budget_ids = visible  # type: ignore[attr-defined]
        return obj.budget_id in visible


MONTH_FORMAT = "%Y-%m"


class UsageMonthsSerializer(serializers.Serializer):
    months = serializers.ListField(
        child=serializers.CharField(), read_only=True, help_text=_("選べる月（`YYYY-MM`。新しい順。先頭が今月）")
    )


class NamedRefSerializer(serializers.Serializer):
    id = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)


class UsagePersonSerializer(serializers.Serializer):
    user = MinimumUserSerializer(read_only=True)
    spent = serializers.DecimalField(max_digits=16, decimal_places=4, read_only=True)
    runs = serializers.IntegerField(read_only=True)


class UsageTaskSerializer(serializers.Serializer):
    category = serializers.ChoiceField(choices=Category.choices, read_only=True)
    task = NamedRefSerializer(read_only=True, allow_null=True, help_text=_("部門・全社・システムのタスク（ほかは空）"))
    spent = serializers.DecimalField(max_digits=16, decimal_places=4, read_only=True)
    runs = serializers.IntegerField(read_only=True)


class BudgetUsageSerializer(serializers.Serializer):
    """計上先の月の利用額・実行回数と、人ごと・タスクごとの内訳（design.md §9.7）"""

    budget = BudgetRefSerializer(read_only=True)
    joined = serializers.BooleanField(read_only=True, help_text=_("所属している部門"))
    month = serializers.CharField(read_only=True)
    spent = serializers.DecimalField(max_digits=16, decimal_places=4, read_only=True)
    runs = serializers.IntegerField(read_only=True, help_text=_("その月に受け付けたRunの数"))
    people = UsagePersonSerializer(many=True, read_only=True)
    tasks = UsageTaskSerializer(many=True, read_only=True)

    @staticmethod
    def entries(targets, month) -> list[dict]:
        """`targets` は（計上先、種類、部門、所属しているか）の並び。計上先がNoneなら、まだ行のない部門（利用は0）。
        計上先をまとめて集計し、利用者・タスクの名前もまとめて読む"""
        ids = [budget.pk for budget, *_rest in targets if budget is not None]
        persons = breakdown.by_person(ids, month) if ids else {}
        by_task = breakdown.by_task(ids, month) if ids else {}
        users = breakdown.users_by_id({pk for b in persons.values() for pk in b.rows})
        named = breakdown.tasks_by_id(
            {task for b in by_task.values() for category, task in b.rows if category == Category.TASK}
        )
        result = []
        for budget, kind, department, joined in targets:
            person = persons.get(budget.pk) if budget is not None else None
            tasks_of = by_task.get(budget.pk) if budget is not None else None
            people = [
                {"user": users[pk], "spent": row.spent, "runs": row.runs}
                for pk, row in (person.rows.items() if person else [])
                if pk in users
            ]
            tasks = []
            for (category, task_id), row in tasks_of.rows.items() if tasks_of else []:
                task = named.get(task_id) if category == Category.TASK else None
                tasks.append(
                    {
                        "category": category,
                        "task": {"id": task.uid, "name": task.name} if task is not None else None,
                        "spent": row.spent,
                        "runs": row.runs,
                    }
                )
            people.sort(key=lambda r: (-r["spent"], -r["runs"]))
            tasks.sort(key=lambda r: (-r["spent"], -r["runs"]))
            result.append(
                {
                    "budget": {"kind": kind, "department": department},
                    "joined": joined,
                    "month": month.strftime(MONTH_FORMAT),
                    "spent": person.spent if person else Decimal(0),
                    "runs": person.runs if person else 0,
                    "people": people,
                    "tasks": tasks,
                }
            )
        return result


class MyUsageItemSerializer(serializers.Serializer):
    category = serializers.ChoiceField(
        choices=Category.choices, read_only=True, help_text=_("自分の利用では、個人のタスクもタスクに入れる")
    )
    id = serializers.CharField(
        read_only=True, allow_null=True, help_text=_("会話・タスクのID（評価・削除した会話では空）")
    )
    name = serializers.CharField(read_only=True, help_text=_("会話の題名・タスクの名前（評価・削除した会話では空）"))
    spent = serializers.DecimalField(max_digits=16, decimal_places=4, read_only=True)
    runs = serializers.IntegerField(read_only=True)


class MyUsageSerializer(serializers.Serializer):
    """自分の利用の月の利用額・実行回数と、会話ごと・タスクごとの内訳（計上先をまたぐ。design.md §9.7）"""

    month = serializers.CharField(read_only=True)
    spent = serializers.DecimalField(max_digits=16, decimal_places=4, read_only=True)
    runs = serializers.IntegerField(read_only=True)
    items = MyUsageItemSerializer(many=True, read_only=True)

    @staticmethod
    def entry(user, month) -> dict:
        result = breakdown.for_user(user, month)
        tasks = breakdown.tasks_by_id(i for c, i in result.rows if c == Category.TASK)
        conversations = breakdown.conversations_by_id(i for c, i in result.rows if c == Category.CONVERSATION)
        items = []
        for (category, ref), row in result.rows.items():
            obj = tasks.get(ref) if category == Category.TASK else conversations.get(ref)
            if category == Category.TASK and obj is not None:
                uid, name = obj.uid, obj.name
            elif category == Category.CONVERSATION and obj is not None:
                uid, name = obj.uid, obj.title
            else:
                uid, name = None, ""
            items.append({"category": category, "id": uid, "name": name, "spent": row.spent, "runs": row.runs})
        items.sort(key=lambda r: (-r["spent"], -r["runs"]))
        return {"month": month.strftime(MONTH_FORMAT), "spent": result.spent, "runs": result.runs, "items": items}
