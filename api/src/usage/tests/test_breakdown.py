"""利用量の内訳（design.md §9.7）。月の選び方、計上先の人ごと・タスクごと、自分の利用、管理画面"""

import csv
import io
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from django.utils import timezone

from conversation.factories import ConversationFactory
from conversation.models import ConversationPurpose
from run.factories import RunFactory
from run.models import Run, RunKind, RunLaunch
from task.factories import TaskDefinitionFactory
from task.models import TaskScope
from usage import breakdown
from usage.models import Budget, UsageLedger, UsagePurpose
from user.factories import DepartmentFactory, DepartmentMembershipFactory, UserFactory, grant

pytestmark = pytest.mark.django_db

MY_BUDGETS = "/api/app/v1/my/budgets/usage/"
MY_USAGE = "/api/app/v1/my/usage/"
MY_MONTHS = "/api/app/v1/my/usage/months/"
MANAGE = "/api/v1/budgets/usage/"
MANAGE_MONTHS = "/api/v1/budgets/months/"


def spend(run: Run, amount: str, *, when: datetime | None = None) -> UsageLedger:
    ledger = UsageLedger.objects.create(
        owner=run.owner,
        run=run,
        budget=run.budget,
        model_version=run.model_version,
        purpose=UsagePurpose.STEP,
        input_tokens=0,
        output_tokens=0,
        cost=Decimal(amount),
    )
    if when is not None:
        UsageLedger.objects.filter(pk=ledger.pk).update(created=when)
    return ledger


def task_run(task, owner, budget, **kwargs) -> Run:
    return RunFactory.create(
        conversation__owner=owner,
        owner=owner,
        budget=budget,
        task=task,
        task_scope=task.scope,
        launch=RunLaunch.MANUAL,
        **kwargs,
    )


@pytest.fixture(name="setup")
def fixture_setup():
    department = DepartmentFactory.create(name="営業")
    budget = Budget.for_department(department)
    alice = DepartmentMembershipFactory.create(department=department, user__display_name="アリス").user
    bob = DepartmentMembershipFactory.create(department=department, user__display_name="ボブ").user
    task = TaskDefinitionFactory.create(scope=TaskScope.DEPARTMENT, department=department, name="請求書の確認")
    personal = TaskDefinitionFactory.create(created_by=bob, name="ボブの秘密のタスク")

    conversation = ConversationFactory.create(owner=alice, title="アリスの会話")
    spend(RunFactory.create(conversation=conversation, budget=budget), "1.5")
    spend(task_run(task, alice, budget), "2")
    spend(task_run(task, bob, budget), "3")
    spend(task_run(personal, bob, budget), "4")
    evaluation = RunFactory.create(conversation__owner=alice, budget=budget, kind=RunKind.EVALUATION)
    spend(evaluation, "0.5")
    # 物理削除したagentセッションの利用（Runが空）
    deleted_run = RunFactory.create(conversation__owner=bob, budget=budget)
    spend(deleted_run, "0.25")
    conversation_of_deleted = deleted_run.conversation
    deleted_run.delete()
    conversation_of_deleted.delete()
    # 修正チャットの中のタスクの編集のRunは、会話のタスクで数える
    fix = ConversationFactory.create(owner=alice, task=task, purpose=ConversationPurpose.TASK_FIX, title="修正チャット")
    spend(RunFactory.create(conversation=fix, budget=budget, kind=RunKind.TASK_EDIT), "1")
    # 先月の利用
    last_month = timezone.localtime().replace(day=1) - timedelta(days=1)
    spend(RunFactory.create(conversation=conversation, budget=budget), "10", when=last_month)
    return {
        "department": department,
        "budget": budget,
        "alice": alice,
        "bob": bob,
        "task": task,
        "conversation": conversation,
    }


def test_parse_month():
    assert breakdown.parse_month("2026-03") == date(2026, 3, 1)
    assert breakdown.parse_month("") == timezone.localtime().date().replace(day=1)
    for value in ("2026-13", "2026-3", "abc", "1999-01"):
        assert breakdown.parse_month(value) is None
    start, end = breakdown.month_range(date(2026, 12, 1))
    assert (start.month, end.year, end.month) == (12, 2027, 1)


def test_budget_breakdown_by_person_and_task(api_client, setup):
    api_client.force_login(setup["alice"])
    res = api_client.get(MY_BUDGETS)
    assert res.status_code == 200
    [entry] = res.json()
    assert entry["budget"]["department"]["name"] == "営業"
    assert entry["joined"] is True
    assert Decimal(entry["spent"]) == Decimal("12.25")
    assert entry["runs"] == 7  # 先月の利用のRunも、作った日時は今月

    people = {p["user"]["display_name"]: (Decimal(p["spent"]), p["runs"]) for p in entry["people"]}
    assert people["アリス"] == (Decimal("5"), 5)
    assert people["ボブ"] == (Decimal("7.25"), 2)

    tasks = {(t["category"], t["task"] and t["task"]["name"]): Decimal(t["spent"]) for t in entry["tasks"]}
    assert tasks == {
        ("task", "請求書の確認"): Decimal("6"),
        ("personal_task", None): Decimal("4"),
        ("conversation", None): Decimal("1.5"),
        ("evaluation", None): Decimal("0.5"),
        ("deleted", None): Decimal("0.25"),
    }
    # 会話の題名・個人のタスクの名前は出さない
    assert "アリスの会話" not in res.content.decode()
    assert "ボブの秘密のタスク" not in res.content.decode()


def test_past_month(api_client, setup):
    api_client.force_login(setup["alice"])
    months = api_client.get(MY_MONTHS).json()["months"]
    current = timezone.localtime().date().replace(day=1)
    previous = (current - timedelta(days=1)).replace(day=1)
    assert months == [current.strftime("%Y-%m"), previous.strftime("%Y-%m")]

    [entry] = api_client.get(MY_BUDGETS, {"month": months[1]}).json()
    assert entry["month"] == months[1]
    assert Decimal(entry["spent"]) == Decimal("10")
    assert entry["runs"] == 0
    assert api_client.get(MY_BUDGETS, {"month": "2026/01"}).status_code == 400


def test_only_visible_budgets(api_client, setup):
    outsider = UserFactory.create()
    api_client.force_login(outsider)
    # 所属のない人はシステムの枠だけ
    entries = api_client.get(MY_BUDGETS).json()
    assert [e["budget"]["kind"] for e in entries] == [2]
    assert entries[0]["spent"] == "0.0000"


def test_my_usage(api_client, setup):
    api_client.force_login(setup["alice"])
    res = api_client.get(MY_USAGE).json()
    assert Decimal(res["spent"]) == Decimal("5")
    items = {(i["category"], i["name"]): (Decimal(i["spent"]), i["runs"]) for i in res["items"]}
    assert items == {
        ("conversation", "アリスの会話"): (Decimal("1.5"), 2),
        ("task", "請求書の確認"): (Decimal("3"), 2),
        ("evaluation", ""): (Decimal("0.5"), 1),
    }
    conversation = next(i for i in res["items"] if i["category"] == "conversation")
    assert conversation["id"] == setup["conversation"].uid

    api_client.force_login(setup["bob"])
    names = {(i["category"], i["name"]) for i in api_client.get(MY_USAGE).json()["items"]}
    assert names == {("task", "請求書の確認"), ("task", "ボブの秘密のタスク"), ("deleted", "")}


def test_manage_breakdown(api_client, setup, app_user):
    api_client.force_login(app_user)
    assert api_client.get(MANAGE, {"budget": "system"}).status_code == 403
    assert api_client.get(MANAGE_MONTHS).status_code == 403

    admin = grant(app_user, "usage.view_budget")
    api_client.force_login(admin)
    res = api_client.get(MANAGE, {"budget": setup["department"].uid})
    assert res.status_code == 200
    assert Decimal(res.json()["spent"]) == Decimal("12.25")
    assert api_client.get(MANAGE, {"budget": "system"}).json()["budget"]["kind"] == 2
    assert api_client.get(MANAGE, {"budget": "missing"}).status_code == 404
    assert len(api_client.get(MANAGE_MONTHS).json()["months"]) == 2


def read_csv(res) -> list[list[str]]:
    assert res.status_code == 200
    assert res["Content-Type"] == "text/csv; charset=utf-8"
    text = b"".join(res.streaming_content).decode("utf-8")
    assert text.startswith("﻿")
    return list(csv.reader(io.StringIO(text[1:])))


def test_export_budget_breakdown(api_client, setup):
    setup["task"].name = "=請求書の確認"
    setup["task"].save(update_fields=["name"])
    api_client.force_login(setup["alice"])
    month = timezone.localtime().strftime("%Y-%m")
    res = api_client.get(MY_BUDGETS + "export/", {"budget": setup["department"].uid})
    assert res["Content-Disposition"] == f'attachment; filename="usage_{month}_{setup["department"].uid}.csv"'
    header, *rows = read_csv(res)
    assert header == ["月", "計上先", "内訳", "種類", "名前", "メールアドレス", "利用額（米ドル）", "実行回数"]
    people = {r[4]: r for r in rows if r[2] == "人"}
    assert people["アリス"] == [month, "営業", "人", "", "アリス", setup["alice"].email, "5.0000", "5"]
    tasks = {(r[3], r[4]): (r[6], r[7]) for r in rows if r[2] == "タスク"}
    # 式として読まれる名前には ' を付ける。個人のタスクの名前は出さない
    assert tasks[("タスク", "'=請求書の確認")] == ("6.0000", "3")
    assert tasks[("個人のタスク", "")] == ("4.0000", "1")
    assert ("削除した会話", "") in tasks
    assert len(rows) == 2 + len(tasks)  # 合計の行は入れない

    # 見られない計上先は404。計上先の指定は必須
    assert api_client.get(MY_BUDGETS + "export/", {"budget": "system"}).status_code == 404
    assert api_client.get(MY_BUDGETS + "export/").status_code == 400
    assert api_client.get(MY_BUDGETS + "export/", {"budget": "x", "month": "2026-13"}).status_code == 400
    api_client.force_login(UserFactory.create())
    assert api_client.get(MY_BUDGETS + "export/", {"budget": setup["department"].uid}).status_code == 404
    header, *rows = read_csv(api_client.get(MY_BUDGETS + "export/", {"budget": "system"}))
    assert rows == []


def test_export_my_usage(api_client, setup):
    api_client.force_login(setup["alice"])
    month = timezone.localtime().strftime("%Y-%m")
    res = api_client.get(MY_USAGE + "export/")
    assert res["Content-Disposition"] == f'attachment; filename="usage_{month}_mine.csv"'
    _header, *rows = read_csv(res)
    assert sorted(rows) == sorted(
        [
            [month, "", "自分の利用", "会話", "アリスの会話", "", "1.5000", "2"],
            [month, "", "自分の利用", "タスク", "請求書の確認", "", "3.0000", "2"],
            [month, "", "自分の利用", "Draftの評価", "", "", "0.5000", "1"],
        ]
    )
    # 先月
    last_month = (timezone.localtime().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    _header, *rows = read_csv(api_client.get(MY_USAGE + "export/", {"month": last_month}))
    assert rows == [[last_month, "", "自分の利用", "会話", "アリスの会話", "", "10.0000", "0"]]


def test_export_manage(api_client, setup, app_user):
    api_client.force_login(app_user)
    assert api_client.get(MANAGE + "export/").status_code == 403

    admin = grant(app_user, "usage.view_budget")
    api_client.force_login(admin)
    month = timezone.localtime().strftime("%Y-%m")
    # 空なら全部門とシステムの枠
    other = Budget.for_department(DepartmentFactory.create(name="経理"))
    spend(RunFactory.create(budget=other), "0.1")
    res = api_client.get(MANAGE + "export/")
    assert res["Content-Disposition"] == f'attachment; filename="usage_{month}_all.csv"'
    _header, *rows = read_csv(res)
    assert {r[1] for r in rows} == {"営業", "経理"}

    _header, *rows = read_csv(api_client.get(MANAGE + "export/", {"budget": setup["department"].uid}))
    assert {r[1] for r in rows} == {"営業"}
    assert api_client.get(MANAGE + "export/", {"budget": "missing"}).status_code == 404
