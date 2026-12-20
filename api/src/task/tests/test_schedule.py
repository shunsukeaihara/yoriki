"""スケジュールの入口（design.md §4.2、authorization.md §5.5・§6）。cron式、入口の管理、予定時刻での起動、止まっていた
間の予定、始められなかったときの記録と通知、個人Connectorを無人で使う設定"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone

from connector.models import Connector
from connector.tests.test_personal import connect
from delivery.models import Destination, Notification, NotificationEvent
from llm.factories import ModelProfileFactory
from run.models import Run, RunEvent, RunEventKind, RunLaunch
from task.cron import CronError, parse
from task.dispatch import SCHEDULE_NOTE
from task.factories import TaskDefinitionFactory
from task.models import SCHEDULE_TRIGGER, TaskDefinition, TaskScope, TriggerBinding, TriggerReceipt
from task.schedule import fire_schedule, fire_schedules
from task.tests.test_webhook import INPUTS, notified
from user.factories import UserFactory, grant
from user.models import User, system_user
from utils.permissions import AppPermission

TOKYO = ZoneInfo("Asia/Tokyo")


def at(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    """東京の時刻"""
    return datetime(year, month, day, hour, minute, tzinfo=TOKYO)


def fired(binding: TriggerBinding, now: datetime) -> TriggerReceipt:
    receipt = fire_schedule(binding.pk, now)
    assert receipt is not None
    return receipt


# --- cron式 ---


@pytest.mark.parametrize(
    ("expression", "moment", "expected"),
    [
        ("*/15 * * * *", at(2026, 12, 7, 9, 7), [at(2026, 12, 7, 9, 15), at(2026, 12, 7, 9, 30)]),
        # 平日の9時（金曜日の後は月曜日）
        ("0 9 * * 1-5", at(2026, 12, 11, 9, 0), [at(2026, 12, 14, 9, 0), at(2026, 12, 15, 9, 0)]),
        ("0 9 * * MON-FRI", at(2026, 12, 11, 9, 0), [at(2026, 12, 14, 9, 0), at(2026, 12, 15, 9, 0)]),
        # 31日のない月は飛ばす
        ("30 8 31 * *", at(2027, 1, 31, 9, 0), [at(2027, 3, 31, 8, 30), at(2027, 5, 31, 8, 30)]),
        # 日と曜日の両方を指定したら、どちらかに合う日（1日か日曜日）
        ("0 0 1 * 0", at(2026, 12, 1, 0, 0), [at(2026, 12, 6, 0, 0), at(2026, 12, 13, 0, 0)]),
        # 曜日の7は日曜日、月の名前
        ("0 12 * JAN 7", at(2026, 12, 31, 0, 0), [at(2027, 1, 3, 12, 0), at(2027, 1, 10, 12, 0)]),
        # 2月29日は閏年にある
        ("0 0 29 2 *", at(2026, 1, 1, 0, 0), [at(2028, 2, 29, 0, 0), at(2032, 2, 29, 0, 0)]),
        ("5,10 1-2/1 * * *", at(2026, 12, 7, 1, 5), [at(2026, 12, 7, 1, 10), at(2026, 12, 7, 2, 5)]),
    ],
)
def test_cron_finds_the_next_times(expression, moment, expected):
    assert parse(expression).upcoming(moment, 2, TOKYO) == expected


@pytest.mark.parametrize(
    "expression",
    [
        "",
        "* * * *",
        "60 * * * *",
        "* 24 * * *",
        "* * 0 * *",
        "* * * 13 *",
        "* * * * 8",
        "5-1 * * * *",
        "*/0 * * * *",
        "a * * * *",
        "1,,2 * * * *",
        "0 0 30 2 *",
        "0 0 31 4,6 *",
    ],
)
def test_cron_refuses_what_it_cannot_read(expression):
    with pytest.raises(CronError):
        parse(expression)


def test_cron_skips_times_that_do_not_exist_in_daylight_saving():
    new_york = ZoneInfo("America/New_York")
    # 2027-03-14 2:30 は存在しない（2時から3時へ進む）
    times = parse("30 2 * * *").upcoming(datetime(2027, 3, 13, 12, 0, tzinfo=new_york), 2, new_york)
    assert times == [datetime(2027, 3, 15, 2, 30, tzinfo=new_york), datetime(2027, 3, 16, 2, 30, tzinfo=new_york)]


# --- 入口の管理 ---


@pytest.fixture(name="manager")
def fixture_manager(db) -> User:
    return grant(UserFactory.create(), AppPermission.MANAGE_COMPANY_TASKS)


@pytest.fixture(name="task")
def fixture_task(db) -> TaskDefinition:
    return TaskDefinitionFactory.create(
        **notified(),
        scope=TaskScope.COMPANY,
        name="日次の集計",
        revision__prompt_template="{{ inputs.vendor }} の集計をしてください。",
        revision__inputs=INPUTS,
    )


def personal_task(owner, **revision) -> TaskDefinition:
    """失敗を本人の画面の通知へ知らせる個人のタスク"""
    return TaskDefinitionFactory.create(
        created_by=owner,
        revision__destination=Destination.personal_in_app(),
        revision__notify_events=["run.failed"],
        revision__model_profile=ModelProfileFactory.create(version__supports_tools=True),
        **{f"revision__{k}": v for k, v in revision.items()},
    )


def _bindings(task: TaskDefinition) -> str:
    return f"/api/app/v1/tasks/{task.uid}/triggers/"


def _create(api_client, user, task, **data):
    api_client.force_login(user)
    body = {"name": "毎朝", "extension": SCHEDULE_TRIGGER, "schedule": "0 9 * * 1-5", **data}
    return api_client.post(_bindings(task), body, format="json")


@pytest.mark.django_db
def test_task_managers_create_a_schedule_without_a_key(api_client, manager, task):
    res = _create(api_client, manager, task, input_values={"vendor": "ACME"})
    assert res.status_code == 201, res.json()
    body = res.json()
    assert body["extension"] == SCHEDULE_TRIGGER
    assert body["extension_name"] == "スケジュール"
    assert body["key"] is None and body["key_prefix"] == "" and body["url"] == ""
    assert body["schedule"] == "0 9 * * 1-5"
    assert body["input_values"] == {"vendor": "ACME"}
    assert body["unattended_connectors"] is False
    assert len(body["upcoming"]) == 5
    binding = TriggerBinding.objects.get(uid=body["id"])
    assert binding.key_hash is None
    assert binding.next_fire_at is not None and binding.next_fire_at > timezone.now()
    assert binding.next_fire_at.astimezone(TOKYO).hour == 9
    # 一覧にも種類が出る。鍵の作り直しの警告は出ない
    listed = api_client.get(_bindings(task)).json()["results"][0]
    assert listed["extension_name"] == "スケジュール"
    assert listed["key_needs_rotation"] is False
    # 鍵の作り直しとサンプルの試しはWebhookだけ
    url = f"{_bindings(task)}{binding.uid}/"
    assert api_client.post(f"{url}rotate_key/").status_code == 400
    assert api_client.post(f"{url}preview/", {"sample": {}}, format="json").status_code == 400


@pytest.mark.django_db
def test_schedule_needs_a_readable_cron_and_failure_notice(api_client, manager, task):
    res = _create(api_client, manager, task, schedule="0 9 30 2 *", input_values={"vendor": "ACME"})
    assert res.status_code == 400 and "schedule" in res.json()
    res = _create(api_client, manager, task, schedule="", input_values={"vendor": "ACME"})
    assert res.status_code == 400 and "schedule" in res.json()
    silent = TaskDefinitionFactory.create(scope=TaskScope.COMPANY)
    res = _create(api_client, manager, silent)
    assert res.status_code == 400 and "task" in res.json()


@pytest.mark.django_db
def test_input_values_are_checked_against_the_task(api_client, manager, task):
    res = _create(api_client, manager, task, input_values={"vendor": "ACME", "amount": "多い", "memo": "x"})
    assert res.status_code == 400
    errors = res.json()["input_values"]
    assert set(errors) == {"amount", "memo"}
    # 必須の項目がない
    res = _create(api_client, manager, task, input_values={})
    assert res.status_code == 400 and "vendor" in res.json()["input_values"]
    # ファイルの項目には値を渡せず、必須のファイルの項目があるタスクには付けられない
    with_file = TaskDefinitionFactory.create(
        **notified(),
        scope=TaskScope.COMPANY,
        revision__inputs=[{"name": "doc", "label": "資料", "type": "file", "required": True}],
    )
    res = _create(api_client, manager, with_file)
    assert res.status_code == 400 and "doc" in res.json()["input_values"]


@pytest.mark.django_db
def test_personal_tasks_get_schedules_and_only_they_keep_the_unattended_setting(api_client, app_user, manager, task):
    mine = personal_task(app_user)
    res = _create(api_client, app_user, mine, unattended_connectors=True)
    assert res.status_code == 201, res.json()
    assert res.json()["unattended_connectors"] is True
    # Webhookは個人のタスクに付けられない
    res = api_client.post(_bindings(mine), {"name": "外から"}, format="json")
    assert res.status_code == 400
    # ほかの人は個人のタスクの入口を作れない
    res = _create(api_client, manager, mine)
    assert res.status_code == 404
    # 全社のタスクでは無人の設定を持たない
    res = _create(api_client, manager, task, input_values={"vendor": "ACME"}, unattended_connectors=True)
    assert res.status_code == 201 and res.json()["unattended_connectors"] is False


@pytest.mark.django_db
def test_saving_and_resuming_recompute_the_next_time(api_client, manager, task):
    res = _create(api_client, manager, task, input_values={"vendor": "ACME"})
    binding = TriggerBinding.objects.get(uid=res.json()["id"])
    url = f"{_bindings(task)}{binding.uid}/"
    res = api_client.patch(url, {"version": 1, "schedule": "15 18 * * *"}, format="json")
    assert res.status_code == 200, res.json()
    binding.refresh_from_db()
    assert binding.next_fire_at is not None and binding.current_revision is not None
    assert binding.next_fire_at.astimezone(TOKYO).time().isoformat() == "18:15:00"
    assert binding.current_revision.input_values == {"vendor": "ACME"}  # 送らなかった値は前の版のまま
    # 停止の間の予定は飛ばし、再開したら今から計算し直す
    TriggerBinding.objects.filter(pk=binding.pk).update(next_fire_at=timezone.now() - timedelta(days=3))
    assert api_client.post(f"{url}suspend/").status_code == 200
    assert fire_schedules() == 0
    assert api_client.post(f"{url}resume/").status_code == 200
    binding.refresh_from_db()
    assert binding.next_fire_at is not None and binding.next_fire_at > timezone.now()
    assert res.json()["upcoming"]


@pytest.mark.django_db
def test_schedule_preview_shows_upcoming_times_or_the_reason(api_client, manager, task):
    api_client.force_login(manager)
    res = api_client.post(f"{_bindings(task)}schedule_preview/", {"schedule": "0 9 * * *"}, format="json")
    assert res.status_code == 200
    assert len(res.json()["upcoming"]) == 5 and res.json()["error"] == ""
    res = api_client.post(f"{_bindings(task)}schedule_preview/", {"schedule": "0 25 * * *"}, format="json")
    assert res.json()["upcoming"] == [] and res.json()["error"]


# --- 予定時刻での起動 ---


def make_schedule(task: TaskDefinition, actor, *, schedule="0 9 * * *", values=None, unattended=False):
    # 1つのタスクの中で入口の名前は重ねられない
    binding, _key = TriggerBinding.create_with_revision(
        task=task,
        name=f"毎朝{TriggerBinding.objects.filter(task=task).count() + 1}",
        actor=actor,
        extension=SCHEDULE_TRIGGER,
        content={
            "event_id_path": "",
            "inputs": [],
            "max_payload_bytes": 1024 * 1024,
            "schedule": schedule,
            "input_values": values if values is not None else {"vendor": "ACME"},
            "unattended_connectors": unattended,
        },
    )
    return binding


def due_at(binding: TriggerBinding, when: datetime) -> None:
    TriggerBinding.objects.filter(pk=binding.pk).update(next_fire_at=when)


@pytest.mark.django_db
@pytest.mark.usefixtures("default_runtime")
def test_a_due_schedule_starts_a_run_once(manager, task):
    binding = make_schedule(task, manager)
    due_at(binding, at(2026, 12, 7, 9, 0))
    now = at(2026, 12, 7, 9, 0) + timedelta(seconds=20)
    assert fire_schedules(now) == 1
    receipt = TriggerReceipt.objects.get(binding=binding)
    run = receipt.run
    assert run is not None
    assert run.launch == RunLaunch.SCHEDULE
    assert run.owner == system_user()
    assert receipt.scheduled_for == at(2026, 12, 7, 9, 0)
    assert receipt.skipped == 0 and receipt.failure == ""
    assert receipt.dedup_key == "schedule:" + at(2026, 12, 7, 9, 0).astimezone(UTC).isoformat()
    first = run.conversation.messages.get()
    assert ">ACME<" in first.body
    event = RunEvent.objects.get(run=run, kind=RunEventKind.USER_MESSAGE)
    assert SCHEDULE_NOTE.format(scheduled="2026-12-07 09:00 JST (Mon)") in event.data["text"]
    assert datetime.fromisoformat(run.manifest["fixed"]["task"]["scheduled_for"]) == at(2026, 12, 7, 9, 0)
    binding.refresh_from_db()
    assert binding.next_fire_at == at(2026, 12, 8, 9, 0)
    # 次の予定時刻の前にもう一度動いても、Runを作らない。同じ予定に戻しても二重にしない
    assert fire_schedules(now) == 0
    due_at(binding, at(2026, 12, 7, 9, 0))
    assert fire_schedule(binding.pk, now) is None
    assert Run.objects.filter(task=task).count() == 1


@pytest.mark.django_db
@pytest.mark.usefixtures("default_runtime")
def test_after_a_stop_only_the_latest_missed_time_runs(manager, task):
    binding = make_schedule(task, manager, schedule="0 * * * *")
    due_at(binding, at(2026, 12, 7, 1, 0))
    receipt = fire_schedule(binding.pk, at(2026, 12, 7, 5, 30))
    assert receipt is not None and receipt.run is not None
    assert receipt.scheduled_for == at(2026, 12, 7, 5, 0)
    assert receipt.skipped == 4
    binding.refresh_from_db()
    assert binding.next_fire_at == at(2026, 12, 7, 6, 0)


@pytest.mark.django_db
@pytest.mark.usefixtures("default_runtime")
def test_suspended_or_deleted_tasks_and_bindings(manager, task):
    binding = make_schedule(task, manager)
    # 入口の停止中は動かさない（記録もしない）
    TriggerBinding.objects.filter(pk=binding.pk).update(suspended=True)
    due_at(binding, at(2026, 12, 7, 9, 0))
    assert fire_schedules(at(2026, 12, 7, 9, 1)) == 0
    assert not TriggerReceipt.objects.exists()
    TriggerBinding.objects.filter(pk=binding.pk).update(suspended=False)
    # タスクの停止中は記録だけで通知しない
    TaskDefinition.objects.filter(pk=task.pk).update(suspended=True)
    receipt = fire_schedule(binding.pk, at(2026, 12, 7, 9, 1))
    assert receipt is not None and receipt.run is None and "停止中" in receipt.failure
    assert not Notification.objects.exists()
    # タスクの削除では記録しない
    TaskDefinition.objects.filter(pk=task.pk).update(suspended=False, deleted=True)
    due_at(binding, at(2026, 12, 8, 9, 0))
    assert fire_schedule(binding.pk, at(2026, 12, 8, 9, 1)) is None
    assert TriggerReceipt.objects.count() == 1


@pytest.mark.django_db
@pytest.mark.usefixtures("default_runtime")
def test_a_failure_is_recorded_and_told_once_to_the_last_saver(api_client, manager, task):
    other = grant(UserFactory.create(), AppPermission.MANAGE_COMPANY_TASKS)
    binding = make_schedule(task, other)
    # 保存した人を変える（通知はこの人へ）
    binding.revise(actor=manager, expected_version=1, **{**_content(binding), "input_values": {"vendor": "B"}})
    # タスクの項目が変わり、固定の値が合わなくなった
    task.revise(
        actor=manager,
        expected_version=task.version_number,
        **{
            **_task_content(task),
            "inputs": [*INPUTS, {"name": "month", "label": "月", "type": "string", "required": True}],
        },
    )
    due_at(binding, at(2026, 12, 7, 9, 0))
    receipt = fire_schedule(binding.pk, at(2026, 12, 7, 9, 1))
    assert receipt is not None and receipt.run is None
    assert "月：" in receipt.failure  # 項目は表示名で示す
    notification = Notification.objects.get()
    assert notification.user == manager
    assert notification.event_type == NotificationEvent.SCHEDULE_FAILED
    assert notification.receipt == receipt and notification.run is None
    assert "毎朝" in notification.message and "月：" in notification.message
    # 同じ理由が続くときは知らせない
    due_at(binding, at(2026, 12, 8, 9, 0))
    assert fired(binding, at(2026, 12, 8, 9, 1)).failure == receipt.failure
    assert Notification.objects.count() == 1
    # 通知欄で見え、管理できなくなったら見えない
    api_client.force_login(manager)
    listed = api_client.get("/api/app/v1/notifications/").json()["results"]
    assert listed[0]["event_type"] == "schedule.failed"
    assert listed[0]["run"] is None and listed[0]["trigger"] == binding.uid
    manager.user_permissions.clear()
    manager = User.objects.get(pk=manager.pk)
    api_client.force_login(manager)
    assert api_client.get("/api/app/v1/notifications/").json()["results"] == []


def _content(binding: TriggerBinding) -> dict:
    from task.models import TRIGGER_REVISION_FIELDS  # noqa: PLC0415

    return {name: getattr(binding.current_revision, name) for name in TRIGGER_REVISION_FIELDS}


def _task_content(task: TaskDefinition) -> dict:
    from task.models import REVISION_FIELDS  # noqa: PLC0415

    task.refresh_from_db()
    return {name: getattr(task.current_revision, name) for name in REVISION_FIELDS}


# --- 個人のタスクと個人Connector ---


@pytest.mark.django_db
@pytest.mark.usefixtures("default_runtime")
def test_personal_schedules_run_as_the_owner_without_personal_connectors_unless_allowed(app_user):
    connect(app_user)
    personal = Connector.objects.get(owner=app_user)
    task = personal_task(app_user, inputs=[])
    binding = make_schedule(task, app_user, values={})
    due_at(binding, at(2026, 12, 7, 9, 0))
    run = fired(binding, at(2026, 12, 7, 9, 1)).run
    assert run is not None and run.owner == app_user
    # 無人で使う設定がなければ、一覧に載せず、使えない
    assert run.manifest["fixed"]["task"]["personal_connectors"] is False
    catalog = run.manifest["fixed"]["connector_catalog"] or {"connectors": []}
    assert personal.name not in [e["name"] for e in catalog["connectors"]]
    from harness.tasks import connector_permitted  # noqa: PLC0415

    assert not connector_permitted(run, personal)
    # 有効にした入口のRunでは使える
    allowed = make_schedule(task, app_user, values={}, unattended=True)
    due_at(allowed, at(2026, 12, 7, 9, 0))
    run = fired(allowed, at(2026, 12, 7, 9, 1)).run
    assert run is not None
    assert run.manifest["fixed"]["task"]["personal_connectors"] is True
    assert connector_permitted(run, personal)


@pytest.mark.django_db
@pytest.mark.usefixtures("default_runtime")
def test_a_chosen_personal_connector_needs_the_unattended_setting(app_user):
    connect(app_user)
    personal = Connector.objects.get(owner=app_user)
    task = personal_task(app_user, inputs=[], connectors=[personal.uid])
    binding = make_schedule(task, app_user, values={})
    due_at(binding, at(2026, 12, 7, 9, 0))
    receipt = fired(binding, at(2026, 12, 7, 9, 1))
    assert receipt.run is None and "無人で使う" in receipt.failure
    assert Notification.objects.get().user == app_user
    # 持ち主が無効なら、記録も通知もしない
    User.objects.filter(pk=app_user.pk).update(is_active=False)
    due_at(binding, at(2026, 12, 8, 9, 0))
    assert fire_schedule(binding.pk, at(2026, 12, 8, 9, 1)) is None


@pytest.mark.django_db
def test_the_list_of_triggers_leaves_out_personal_schedules(api_client, app_user, manager, task):
    mine = personal_task(app_user)
    make_schedule(mine, app_user, values={})
    shared = make_schedule(task, manager)
    viewer = grant(UserFactory.create(), "task.view_triggerbinding")
    api_client.force_login(viewer)
    rows = api_client.get("/api/v1/trigger_bindings/").json()["results"]
    assert [(row["id"], row["extension_name"], row["key_prefix"]) for row in rows] == [(shared.uid, "スケジュール", "")]
