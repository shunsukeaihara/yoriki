"""利用量の内訳のCSVの書き出し（design.md §9.7）。画面と同じ内訳を、1行を内訳の1行にして縦に並べる。
計上先の合計の行は入れない（集計で出せる）"""

from collections.abc import Iterable, Iterator
from datetime import date

from django.utils.translation import gettext as _

from .breakdown import Category
from .serializers import MONTH_FORMAT


def header() -> list[str]:
    return [
        _("月"),
        _("計上先"),
        _("内訳"),
        _("種類"),
        _("名前"),
        _("メールアドレス"),
        _("利用額（米ドル）"),
        _("実行回数"),
    ]


def _budget_name(entry: dict) -> str:
    department = entry["budget"]["department"]
    return department.name if department is not None else _("システムの枠")


def budget_rows(entries: Iterable[dict]) -> Iterator[list]:
    """計上先ごとの内訳（BudgetUsageSerializer.entries() の並び）。人ごと、タスクごとの順"""
    categories = dict(Category.choices)
    for entry in entries:
        month, budget = entry["month"], _budget_name(entry)
        for person in entry["people"]:
            user = person["user"]
            name = user.display_name or user.email
            yield [month, budget, _("人"), "", name, user.email, f"{person['spent']:.4f}", person["runs"]]
        for task in entry["tasks"]:
            name = task["task"]["name"] if task["task"] else ""
            kind = str(categories[task["category"]])
            yield [month, budget, _("タスク"), kind, name, "", f"{task['spent']:.4f}", task["runs"]]


def my_rows(entry: dict) -> Iterator[list]:
    """自分の利用（MyUsageSerializer.entry()）。計上先をまたぐので、計上先の列は空"""
    categories = dict(Category.choices)
    for item in entry["items"]:
        kind = str(categories[item["category"]])
        yield [entry["month"], "", _("自分の利用"), kind, item["name"], "", f"{item['spent']:.4f}", item["runs"]]


def filename(month: date, suffix: str) -> str:
    return f"usage_{month.strftime(MONTH_FORMAT)}_{suffix}.csv"
