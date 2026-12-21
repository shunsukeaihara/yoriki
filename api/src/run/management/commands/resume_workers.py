"""Workerのdrainを解除するコマンド（deployment.md §6）。順番待ちのRunは、1分ごとのReconcilerが送り直して動き出す。

`--worker` を指定しなければ、すべてのWorkerのdrain（`drain_workers` を `--worker` なしで流したもの）だけを解除し、
1台ごとのdrainは残す（再起動中のサーバーを誤って戻さない）。

Usage:
    python manage.py resume_workers
    python manage.py resume_workers --worker 3f2a9c1b7d4e
"""

from django.core.management.base import BaseCommand, CommandError

from run.models import Worker, WorkerDrain


class Command(BaseCommand):
    help = "Workerのdrainを解除する"

    def add_arguments(self, parser):
        parser.add_argument("--worker", help="この名前のWorkerだけのdrainを解除する")

    def handle(self, *args, **options):
        if name := options["worker"]:
            worker = Worker.objects.filter(name=name).first()
            if worker is None:
                raise CommandError(f"Worker {name} はありません（drain_workers --list で一覧を見られます）。")
            if worker.stop_drain():
                self.stdout.write(self.style.SUCCESS(f"Worker {name} のdrainを解除しました。"))
            else:
                self.stdout.write(f"Worker {name} はdrain中ではありません。")
            return
        if WorkerDrain.stop():
            self.stdout.write(self.style.SUCCESS("drainを解除しました。順番待ちのRunは1〜2分のうちに動き出します。"))
        else:
            self.stdout.write("drain中ではありません。")
        if names := list(Worker.objects.filter(draining__isnull=False).order_by("name").values_list("name", flat=True)):
            self.stdout.write(f"1台ごとのdrainは残っています: {', '.join(names)}（解除は --worker）")
