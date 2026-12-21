"""Workerをdrainするコマンド（deployment.md §6）。drainしたqclusterは新しいAttemptを始めなくなり、動いているRunは
次の区切りで保存してWorkerを手放し、順番待ちに戻る。解除は `resume_workers`（再起動だけでは解除されない）。

`--worker` を指定しなければ、すべてのqclusterをdrainする。指定すれば、そのqclusterだけをdrainし、順番待ちに戻った
Runはほかのqclusterが続きから動かす。名前は `--list` で見る（コンテナのhostname）。

動いているバックグラウンドのジョブとサブエージェントは止めずに、終わるのを待つ（ジョブは長くてもAttemptの上限まで）。
待つのをやめても（Ctrl-C・`--timeout`）、drainは続く。

Usage:
    # Workerの一覧を見る
    python manage.py drain_workers --list

    # すべてのWorkerのdrainを始める（待たない。drain中に流すと、動いている数だけを表示する）
    python manage.py drain_workers

    # 動いているものがなくなるまで待つ
    python manage.py drain_workers --wait

    # 1台だけをdrainし、30分まで待つ。残っていればエラーで終わる
    python manage.py drain_workers --worker 3f2a9c1b7d4e --wait --timeout 1800
"""

import time
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count
from django.utils import timezone

from run.models import WORKER_STALE_SECONDS, ExecutionAttempt, Worker, WorkerDrain

POLL_SECONDS = 5


class Command(BaseCommand):
    help = "Workerで新しい実行を止め、動いているRunに保存してWorkerを手放させる"

    def add_arguments(self, parser):
        parser.add_argument("--worker", help="この名前のWorkerだけをdrainする（--list で見る）")
        parser.add_argument("--list", action="store_true", help="Workerの一覧を表示する（drainはしない）")
        parser.add_argument("--wait", action="store_true", help="動いているものがなくなるまで待つ")
        parser.add_argument("--timeout", type=int, help="待つ秒数の上限（--wait のとき。指定しなければ上限なし）")

    def handle(self, *args, **options):
        if options["list"]:
            if options["worker"] or options["wait"] or options["timeout"] is not None:
                raise CommandError("--list はほかの指定と一緒に使えません。")
            self._list()
            return
        if options["timeout"] is not None and not options["wait"]:
            raise CommandError("--timeout は --wait と一緒に指定してください。")
        worker = self._start(options["worker"])
        deadline = None if options["timeout"] is None else time.monotonic() + options["timeout"]
        shown: tuple[int, int] | None = None
        while True:
            counts = self._live(worker)
            if counts == (0, 0):
                self.stdout.write(self.style.SUCCESS("動いているものはありません。"))
                return
            if counts != shown:
                self.stdout.write(f"動いているもの: Run {counts[0]:,}件、サブエージェント {counts[1]:,}件")
                shown = counts
            if not options["wait"]:
                return
            if not self._still_draining(worker):
                raise CommandError("待っている間にdrainが解除されました。")
            if deadline is not None and time.monotonic() >= deadline:
                raise CommandError("時間内に終わりませんでした。drainは続いています（解除は resume_workers）。")
            time.sleep(POLL_SECONDS)

    def _start(self, name: str | None) -> Worker | None:
        """drainを始める。1台だけなら、そのWorkerを返す"""
        if not name:
            self.stdout.write("drainを始めました。" if WorkerDrain.start() else "すでにdrain中です。")
            return None
        worker = Worker.objects.filter(name=name).first()
        if worker is None:
            raise CommandError(f"Worker {name} はありません（--list で一覧を見られます）。")
        if worker.start_drain():
            self.stdout.write(f"Worker {name} のdrainを始めました。")
        else:
            self.stdout.write(f"Worker {name} はすでにdrain中です。")
        others = Worker.objects.exclude(pk=worker.pk).filter(
            draining__isnull=True, last_seen__gte=timezone.now() - timedelta(seconds=WORKER_STALE_SECONDS)
        )
        if not others.exists():
            self.stdout.write(self.style.WARNING("ほかに動けるWorkerがないので、Runは順番待ちのままになります。"))
        return worker

    @staticmethod
    def _still_draining(worker: Worker | None) -> bool:
        if worker is None:
            return WorkerDrain.is_active()
        return Worker.objects.filter(pk=worker.pk, draining__isnull=False).exists()

    @staticmethod
    def _live(worker: Worker | None) -> tuple[int, int]:
        """leaseの切れたものは、Workerが落ちたものとして数えない（Reconcilerが閉じる）"""
        live = ExecutionAttempt.objects.filter(ended__isnull=True, lease_expires__gt=timezone.now())
        if worker is not None:
            live = live.filter(worker=worker.name)
        return (live.filter(subagent__isnull=True).count(), live.filter(subagent__isnull=False).count())

    def _list(self) -> None:
        if WorkerDrain.is_active():
            self.stdout.write(self.style.WARNING("すべてのWorkerがdrain中です（解除は resume_workers）。"))
        now = timezone.now()
        running = dict(
            ExecutionAttempt.objects.filter(ended__isnull=True, lease_expires__gt=now)
            .values("worker")
            .annotate(n=Count("pk"))
            .values_list("worker", "n")
        )
        workers = Worker.objects.order_by("name")
        if not workers:
            self.stdout.write("記録のあるWorkerはありません。")
            return
        for worker in workers:
            state = "動作中" if worker.alive else "止まった"
            if worker.draining:
                state += "・drain中"
            seen = timezone.localtime(worker.last_seen).strftime("%Y-%m-%d %H:%M:%S")
            count = running.get(worker.name, 0)
            self.stdout.write(f"{worker.name}\t{state}\t動いているAttempt {count:,}件\t最後に確かめた時刻 {seen}")
