"""スケジュールの入口の受付の記録の清掃（design.md §4.2・§8）"""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from delivery.models import Notification, NotificationEvent
from task.cleanup import UNSTARTED_RECEIPT_DAYS, cleanup_receipts
from task.models import TriggerBinding, TriggerReceipt
from task.tests.test_schedule import at, due_at, fired, fixture_manager, fixture_task, make_schedule  # noqa: F401  fixtureを使う


def _receipt(binding: TriggerBinding, *, days: int, failure: str = "失敗", key: str = "") -> TriggerReceipt:
    """受けてから `days` 日の、Runを持たない受付"""
    assert binding.current_revision is not None
    receipt = TriggerReceipt.objects.create(
        binding=binding,
        binding_revision=binding.current_revision,
        dedup_key=key,
        payload_sha256="0" * 64,
        payload_size=0,
        content_type="",
        failure=failure,
    )
    TriggerReceipt.objects.filter(pk=receipt.pk).update(created=timezone.now() - timedelta(days=days))
    return receipt


def _webhook(task, actor) -> TriggerBinding:
    binding, _key = TriggerBinding.create_with_revision(
        task=task,
        name="受信",
        actor=actor,
        content={
            "event_id_path": "",
            "inputs": [],
            "max_payload_bytes": 1024 * 1024,
            "schedule": "",
            "input_values": {},
            "unattended_connectors": False,
        },
    )
    return binding


@pytest.mark.django_db
@pytest.mark.usefixtures("default_runtime")
def test_old_receipts_without_a_run_go_except_the_latest(manager, task):
    binding = make_schedule(task, manager)
    # Runを持つ受付は、古くても残す
    due_at(binding, at(2026, 11, 1, 9, 0))
    started = fired(binding, at(2026, 11, 1, 9, 1))
    assert started.run is not None
    TriggerReceipt.objects.filter(pk=started.pk).update(created=timezone.now() - timedelta(days=60))
    old = _receipt(binding, days=UNSTARTED_RECEIPT_DAYS + 5, key="schedule:a")
    purged = _receipt(binding, days=UNSTARTED_RECEIPT_DAYS + 2, failure="", key="schedule:b")  # Runを物理削除した
    notification = Notification.objects.create(
        user=manager, receipt=old, task=task, event_type=NotificationEvent.SCHEDULE_FAILED, task_name=task.name
    )
    recent = _receipt(binding, days=UNSTARTED_RECEIPT_DAYS - 1, key="schedule:c")
    # 入口ごとの最新の1件は、古くても残す（同じ理由の通知を繰り返さないため）
    other = make_schedule(task, manager)
    latest = _receipt(other, days=UNSTARTED_RECEIPT_DAYS + 10, key="schedule:d")
    older = _receipt(other, days=UNSTARTED_RECEIPT_DAYS + 20, key="schedule:e")
    # Webhookの受付は消さない
    webhook = _receipt(_webhook(task, manager), days=UNSTARTED_RECEIPT_DAYS + 30, failure="")

    assert cleanup_receipts(dry_run=True) == 3
    assert TriggerReceipt.objects.count() == 7
    assert cleanup_receipts() == 3
    remaining = set(TriggerReceipt.objects.values_list("pk", flat=True))
    assert remaining == {started.pk, recent.pk, latest.pk, webhook.pk}
    assert {old.pk, purged.pk, older.pk}.isdisjoint(remaining)
    # その受付を指す画面の通知も消える
    assert not Notification.objects.filter(pk=notification.pk).exists()
    assert cleanup_receipts() == 0


@pytest.mark.django_db
def test_cleanup_deletes_in_batches(manager, task, monkeypatch):
    monkeypatch.setattr("task.cleanup.BATCH_SIZE", 2)
    binding = make_schedule(task, manager)
    for number in range(5):
        _receipt(binding, days=UNSTARTED_RECEIPT_DAYS + 10 - number, key=f"schedule:{number}")
    assert cleanup_receipts() == 4
    assert TriggerReceipt.objects.get().dedup_key == "schedule:4"


@pytest.mark.django_db
def test_the_command_counts_or_cleans(manager, task, capsys):
    binding = make_schedule(task, manager)
    _receipt(binding, days=UNSTARTED_RECEIPT_DAYS + 2, key="schedule:a")
    _receipt(binding, days=UNSTARTED_RECEIPT_DAYS + 1, key="schedule:b")
    call_command("cleanup_trigger_receipts", "--dry-run")
    assert "1件が対象" in capsys.readouterr().out
    assert TriggerReceipt.objects.count() == 2
    call_command("cleanup_trigger_receipts")
    assert "1件を消しました" in capsys.readouterr().out
    assert TriggerReceipt.objects.count() == 1
