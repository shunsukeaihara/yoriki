"""スケジュールの入口の受付の記録の清掃（design.md §4.2・§8）。

Runを持たない受付（始められなかった・停止中で動かさなかった・Runを物理削除した）は、受けてから30日で行を消す。その受付を
指す画面の通知も一緒に消える（CASCADE）。入口ごとの最新の1件は残す（同じ理由が続くときに通知を繰り返さないため。
task/schedule.py）。Runを持つ受付は履歴と同じく自動では消さない。Webhookの受付は消さない（重複のキーに使うため）。
"""

from datetime import timedelta

from django.db.models import OuterRef, Subquery
from django.utils import timezone

from .models import SCHEDULE_TRIGGER, TriggerReceipt

# Runを持たないスケジュールの受付の行を残す日数（基盤の設定にはしない）
UNSTARTED_RECEIPT_DAYS = 30
# 1回に消す行の数（毎分の式で停止したままの入口は1日に1440行ずつ増えるので、分けて消す）
BATCH_SIZE = 1000


def _targets():
    latest = TriggerReceipt.objects.filter(binding=OuterRef("binding")).order_by("-created", "-pk").values("pk")[:1]
    return TriggerReceipt.objects.filter(
        binding__extension=SCHEDULE_TRIGGER,
        run__isnull=True,
        created__lt=timezone.now() - timedelta(days=UNSTARTED_RECEIPT_DAYS),
    ).exclude(pk=Subquery(latest))


def cleanup_receipts(*, dry_run: bool = False) -> int:
    """受けてから日数を過ぎた、Runを持たないスケジュールの受付を消す。消した（`dry_run` なら対象の）受付の数"""
    if dry_run:
        return _targets().count()
    total = 0
    while pks := list(_targets().order_by("pk").values_list("pk", flat=True)[:BATCH_SIZE]):
        TriggerReceipt.objects.filter(pk__in=pks).delete()
        total += len(pks)
    return total
