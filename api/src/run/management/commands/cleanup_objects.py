"""参照のないファイルを清掃するコマンド（design.md §8）。送らなかった添付、どこからも参照されない資料の版とwheel、
確定する前に落ちたsnapshot・サブエージェントへのコピーとDBに記録する前に落ちたファイルの記録のない実体、Localの保存先の
書き込み途中の一時ファイル。

同じ処理をQ2のSchedule（run.tasks.cleanup_objects）が1時間に1回行う。qclusterを止めている間に、手で流すために使う。

Usage:
    # 対象の件数だけを表示する
    python manage.py cleanup_objects --dry-run

    # 清掃する
    python manage.py cleanup_objects
"""

from django.core.management.base import BaseCommand

from harness.cleanup import cleanup_objects


class Command(BaseCommand):
    help = "送らなかった添付・参照のない資料の版とwheel・記録のない実体等、参照のないファイルを清掃する"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="変更せずに対象の件数を表示する")

    def handle(self, *args, **options):
        result = cleanup_objects(dry_run=options["dry_run"])
        lines = [
            ("送らなかった添付", result.attachments),
            ("参照のない資料の版", result.resources),
            ("参照のないwheel", result.wheels),
            ("保存先の記録のない実体", result.objects),
            ("書き込み途中の一時ファイル", result.temporaries),
        ]
        if options["dry_run"]:
            for label, count in lines:
                self.stdout.write(f"{label}: {count:,}件が対象")
            self.stdout.write(f"削除を予約したファイル: {result.files:,}件（{result.size:,}バイト）")
            return
        for label, count in lines:
            self.stdout.write(self.style.SUCCESS(f"{label}: {count:,}件を消しました"))
        self.stdout.write(
            self.style.SUCCESS(f"ファイルの実体: {result.files:,}件（{result.size:,}バイト）を消しました")
        )
        if result.failed:
            self.stdout.write(self.style.WARNING(f"消せずに残ったもの: {result.failed:,}件（次の清掃でやり直します）"))
