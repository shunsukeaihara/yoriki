"""タスクのQ2のtask（design.md §4.2）"""

from .schedule import fire_schedules as _fire_schedules


def fire_schedules() -> int:
    """予定時刻を過ぎたスケジュールの入口のRunを作る（1分ごとのSchedule）"""
    return _fire_schedules()


def cleanup_trigger_receipts() -> None:
    """Runを持たないスケジュールの受付の記録を、受けてから30日で消す。Q2のScheduleで1日に1回呼ぶ（design.md §8）"""
    from .cleanup import cleanup_receipts  # noqa: PLC0415

    cleanup_receipts()
