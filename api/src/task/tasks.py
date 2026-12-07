"""タスクのQ2のtask（design.md §4.2）"""

from .schedule import fire_schedules as _fire_schedules


def fire_schedules() -> int:
    """予定時刻を過ぎたスケジュールの入口のRunを作る（1分ごとのSchedule）"""
    return _fire_schedules()
