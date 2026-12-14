"""画面の通知を、作ってから90日で消すコマンド（design.md §8）。

同じ処理をQ2のSchedule（delivery.tasks.cleanup_notifications）が1日に1回行う。qclusterを止めている間に、手で流すために
使う。

Usage:
    # 対象の件数だけを表示する
    python manage.py cleanup_notifications --dry-run

    # 清掃する
    python manage.py cleanup_notifications
"""

from django.core.management.base import BaseCommand

from delivery.cleanup import cleanup_notifications


class Command(BaseCommand):
    help = "画面の通知を、作ってから90日で消す"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="変更せずに対象の件数を表示する")

    def handle(self, *args, **options):
        count = cleanup_notifications(dry_run=options["dry_run"])
        if options["dry_run"]:
            self.stdout.write(f"画面の通知: {count:,}件が対象")
            return
        self.stdout.write(self.style.SUCCESS(f"画面の通知: {count:,}件を消しました"))
