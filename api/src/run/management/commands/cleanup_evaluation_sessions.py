"""Draftの評価のRunの会話を、評価が終わってから90日で物理削除するコマンド（design.md §8）。

利用者が消す操作がないので、物理削除（purge_deleted_sessions）と同じ処理で消す。評価の結果の行は残し、Runへの参照を
空にする。同じ処理をQ2のSchedule（run.tasks.cleanup_evaluation_sessions）が1日に1回行う。qclusterを止めている間に、
手で流すために使う。

Usage:
    # 対象の件数とファイルの数・大きさだけを表示する
    python manage.py cleanup_evaluation_sessions --dry-run

    # 清掃する
    python manage.py cleanup_evaluation_sessions
"""

from django.core.management.base import BaseCommand

from run.purge import purge_finished_evaluations


class Command(BaseCommand):
    help = "Draftの評価のRunの会話を、評価が終わってから90日で物理削除する"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="変更せずに対象の件数を表示する")

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        result = purge_finished_evaluations(dry_run=dry_run)
        verb = "が対象" if dry_run else "を消しました"
        style = self.style.SUCCESS if not dry_run else (lambda text: text)
        self.stdout.write(style(f"評価の会話: {result.sessions.total():,}件{verb}"))
        self.stdout.write(style(f"ファイル: {result.files:,}件（{result.size:,}バイト）{verb}"))
        if result.deferred:
            self.stdout.write(
                self.style.WARNING(
                    f"今回は消さないもの: {result.deferred:,}件（動いている実行・消し残したワークスペースがある。"
                    "次の清掃でまた調べます）"
                )
            )
        if result.remaining:
            label = "削除を予約したまま残っているファイル" if dry_run else "消せずに残ったファイル"
            self.stdout.write(self.style.WARNING(f"{label}: {result.remaining:,}件（次の清掃で消し直します）"))
