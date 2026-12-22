"""Workerの一覧と1台だけのdrain、全体のdrain中の状態の表示（deployment.md §6）。全体のdrainは test_drain.py"""

from datetime import timedelta
from io import StringIO
from unittest import mock

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from .factories import RunFactory
from .models import (
    WORKER_FORGET_AFTER,
    WORKER_STALE_SECONDS,
    ExecutionAttempt,
    RunStatus,
    Worker,
    WorkerDrain,
)
from .tasks import claim_run, cleanup_workers
from .workers import worker_name

pytestmark = pytest.mark.django_db

WORKERS = "/api/v1/workers/"


def command(name: str, **options) -> str:
    out = StringIO()
    call_command(name, stdout=out, **options)
    return out.getvalue()


def worker(name: str | None = None, *, seen: timedelta = timedelta(0)) -> Worker:
    at = timezone.now() - seen
    return Worker.objects.create(name=name or worker_name(), started=at, last_seen=at)


class TestBeat:
    def test_records_a_new_worker(self):
        Worker.beat("w1")
        recorded = Worker.objects.get(name="w1")
        assert recorded.alive
        assert recorded.started == recorded.last_seen

    def test_skips_beats_shorter_than_the_interval(self):
        recorded = worker("w1", seen=timedelta(seconds=10))
        Worker.beat("w1")
        assert Worker.objects.get(pk=recorded.pk).last_seen == recorded.last_seen

    def test_keeps_the_start_while_alive(self):
        recorded = worker("w1", seen=timedelta(seconds=40))
        Worker.beat("w1")
        updated = Worker.objects.get(pk=recorded.pk)
        assert updated.last_seen > recorded.last_seen
        assert updated.started == recorded.started

    def test_restarted_worker_keeps_its_drain(self):
        """止まっていた（記録が途切れた）Workerが同じ名前で動き出したら、動き始めた時刻を今にし、drainの印は残す"""
        recorded = worker("w1", seen=timedelta(seconds=WORKER_STALE_SECONDS + 10))
        recorded.start_drain()
        assert not recorded.alive
        Worker.beat("w1")
        updated = Worker.objects.get(pk=recorded.pk)
        assert updated.alive
        assert updated.started > recorded.started
        assert updated.draining is not None


def test_cleanup_forgets_old_workers_but_keeps_drained_ones():
    old = WORKER_FORGET_AFTER + timedelta(minutes=1)
    worker("gone", seen=old)
    worker("drained", seen=old).start_drain()
    worker("recent", seen=WORKER_FORGET_AFTER - timedelta(minutes=1))
    cleanup_workers()
    assert set(Worker.objects.values_list("name", flat=True)) == {"drained", "recent"}


class TestOneWorkerDrain:
    def test_drained_worker_does_not_claim(self):
        run = RunFactory.create(status=RunStatus.QUEUED)
        here = worker()
        here.start_drain()
        assert claim_run(run.pk) is None
        run.refresh_from_db()
        assert run.status == RunStatus.QUEUED

        here.stop_drain()
        assert claim_run(run.pk) is not None

    def test_other_workers_keep_claiming(self):
        run = RunFactory.create(status=RunStatus.QUEUED)
        worker()
        worker("other").start_drain()
        assert claim_run(run.pk) is not None

    def test_command_drains_and_resumes_one_worker(self):
        worker("w1")
        worker("w2")
        output = command("drain_workers", worker="w1")
        assert "Worker w1 のdrainを始めました" in output
        assert "ほかに動けるWorker" not in output
        assert "すでにdrain中" in command("drain_workers", worker="w1")
        assert not WorkerDrain.is_active()
        assert Worker.is_draining("w1")
        assert not Worker.is_draining("w2")

        assert "解除しました" in command("resume_workers", worker="w1")
        assert not Worker.is_draining("w1")
        assert "drain中ではありません" in command("resume_workers", worker="w1")

    def test_command_warns_when_no_other_worker_can_run(self):
        worker("w1")
        worker("stopped", seen=timedelta(seconds=WORKER_STALE_SECONDS + 10))
        worker("w2").start_drain()
        assert "ほかに動けるWorkerがない" in command("drain_workers", worker="w1")

    def test_unknown_worker_is_an_error(self):
        with pytest.raises(CommandError, match="ありません"):
            command("drain_workers", worker="nope")
        with pytest.raises(CommandError, match="ありません"):
            command("resume_workers", worker="nope")

    def test_wait_counts_only_that_worker(self):
        worker("w1")
        ExecutionAttempt.start(RunFactory.create(status=RunStatus.RUNNING), worker="w2")
        here = ExecutionAttempt.start(RunFactory.create(status=RunStatus.RUNNING), worker="w1")
        with mock.patch("run.management.commands.drain_workers.time.sleep", side_effect=lambda _s: here.end()):
            output = command("drain_workers", worker="w1", wait=True)
        assert "Run 1件" in output
        assert "動いているものはありません" in output

    def test_wait_stops_when_that_drain_is_lifted(self):
        target = worker("w1")
        ExecutionAttempt.start(RunFactory.create(status=RunStatus.RUNNING), worker="w1")
        with (
            mock.patch("run.management.commands.drain_workers.time.sleep", side_effect=lambda _s: target.stop_drain()),
            pytest.raises(CommandError, match="解除されました"),
        ):
            command("drain_workers", worker="w1", wait=True)

    def test_resume_without_worker_keeps_the_drain_of_one_worker(self):
        worker("w1").start_drain()
        WorkerDrain.start()
        output = command("resume_workers")
        assert "drainを解除しました" in output
        assert "1台ごとのdrainは残っています: w1" in output
        assert not WorkerDrain.is_active()
        assert Worker.is_draining("w1")


def test_list_shows_workers():
    worker("w1").start_drain()
    worker("w2", seen=timedelta(seconds=WORKER_STALE_SECONDS + 10))
    ExecutionAttempt.start(RunFactory.create(status=RunStatus.RUNNING), worker="w1")
    WorkerDrain.start()
    output = command("drain_workers", list=True)
    assert "すべてのWorkerがdrain中" in output
    assert "w1\t動作中・drain中\t動いているAttempt 1件" in output
    assert "w2\t止まった\t動いているAttempt 0件" in output
    with pytest.raises(CommandError, match="--list"):
        command("drain_workers", list=True, worker="w1")


def test_queued_runs_show_the_full_drain():
    queued = RunFactory.create(status=RunStatus.QUEUED)
    running = RunFactory.create(status=RunStatus.RUNNING)
    assert queued.get_status_display() == "順番待ち"
    # 1台だけのdrainでは添えない
    worker().start_drain()
    assert queued.get_status_display() == "順番待ち"
    WorkerDrain.start()
    assert queued.get_status_display() == "順番待ち（更新のため実行を止めています）"
    assert running.get_status_display() == "作業中"


class TestManage:
    def test_only_platform_admins_manage_workers(self, api_client, app_user, admin_user):
        target = worker("w1")
        api_client.force_login(app_user)
        assert api_client.get(WORKERS).status_code == 403
        assert api_client.post(f"{WORKERS}drain/").status_code == 403
        assert api_client.post(f"{WORKERS}{target.uid}/drain/").status_code == 403
        assert not WorkerDrain.is_active()
        assert not Worker.is_draining("w1")

        api_client.force_login(admin_user)
        assert api_client.get(WORKERS).status_code == 200

    def test_lists_workers(self, api_client, admin_user):
        worker("w1")
        worker("w2", seen=timedelta(seconds=WORKER_STALE_SECONDS + 10)).start_drain()
        ExecutionAttempt.start(RunFactory.create(status=RunStatus.RUNNING), worker="w1")
        ended = ExecutionAttempt.start(RunFactory.create(status=RunStatus.RUNNING), worker="w1")
        ended.end()
        api_client.force_login(admin_user)
        items = {w["name"]: w for w in api_client.get(WORKERS).json()["results"]}
        assert (items["w1"]["alive"], items["w1"]["draining"], items["w1"]["running_attempts"]) == (True, None, 1)
        assert items["w2"]["alive"] is False
        assert items["w2"]["draining"] is not None
        assert items["w2"]["running_attempts"] == 0

    def test_drains_and_resumes_all_workers(self, api_client, admin_user):
        api_client.force_login(admin_user)
        assert api_client.get(f"{WORKERS}drain/").json() == {"active": False, "started": None}
        res = api_client.post(f"{WORKERS}drain/")
        assert res.status_code == 200
        assert res.json()["active"] is True
        assert WorkerDrain.is_active()
        assert api_client.get(f"{WORKERS}drain/").json()["active"] is True
        assert api_client.delete(f"{WORKERS}drain/").json()["active"] is False
        assert not WorkerDrain.is_active()

    def test_drains_and_resumes_one_worker(self, api_client, admin_user):
        target = worker("w1")
        api_client.force_login(admin_user)
        res = api_client.post(f"{WORKERS}{target.uid}/drain/")
        assert res.status_code == 200
        assert res.json()["draining"] is not None
        assert Worker.is_draining("w1")
        assert not WorkerDrain.is_active()
        res = api_client.delete(f"{WORKERS}{target.uid}/drain/")
        assert res.json()["draining"] is None
        assert not Worker.is_draining("w1")
