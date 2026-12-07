"""スケジュールの入口（design.md §4.2、authorization.md §6）。

入口ごとにQ2のScheduleを作らず、1分ごとのSchedule（`task.tasks.fire_schedules`）が、次の予定時刻を過ぎた入口を探して
Runを作る。止まっていて過ぎた予定は、最新の1回だけ動かし、それより前は飛ばして数を受付の記録に残す。重複のキーは
予定時刻（同じ予定で二重にRunを作らない）。

始められなかったときは、Runを空にした受付の記録に理由を残し、画面の通知を送る（個人のタスクは本人、ほかは入口の今の
版を保存した人。今もタスクを管理できるときだけ）。同じ入口で同じ理由が続くときは、最初の1回だけ通知する。タスクの
停止中は記録だけにし、タスクの削除・個人のタスクの持ち主の無効化では記録もしない。
"""

import hashlib
import json
import logging
from datetime import datetime
from functools import partial

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from delivery.models import Notification, NotificationEvent
from run.models import RunLaunch
from stream.notifier import notify_notification
from user.models import system_user

from .cron import CronError, parse
from .dispatch import InvalidInputs, start_task_run
from .errors import CannotRun
from .models import (
    SCHEDULE_KEY_PREFIX,
    SCHEDULE_TRIGGER,
    TaskAction,
    TaskDefinition,
    TaskScope,
    TriggerBinding,
    TriggerReceipt,
)

logger = logging.getLogger(__name__)

# 止まっていて過ぎた予定を数える上限（毎分の式で長く止まっていても、数え続けない）
MAX_SKIPPED_COUNT = 100_000


def due_bindings(now: datetime | None = None):
    now = now or timezone.now()
    return TriggerBinding.objects.alive().filter(
        extension=SCHEDULE_TRIGGER, suspended=False, next_fire_at__isnull=False, next_fire_at__lte=now
    )


def fire_schedules(now: datetime | None = None) -> int:
    """予定時刻を過ぎた入口をすべて動かす。動かした（受付の記録を作った）入口の数"""
    now = now or timezone.now()
    fired = 0
    for pk in due_bindings(now).order_by("next_fire_at", "pk").values_list("pk", flat=True):
        try:
            if fire_schedule(pk, now) is not None:
                fired += 1
        except Exception:
            # 1つの入口の失敗で、ほかの入口を止めない
            logger.exception("スケジュールの入口を動かせませんでした: binding=%s", pk)
    return fired


def _inputs_digest(values: dict) -> str:
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def fire_schedule(binding_pk: int, now: datetime | None = None) -> TriggerReceipt | None:
    """1つの入口の、過ぎた予定のうち最新の1回を動かす。作った受付の記録（記録しなかったら None）"""
    now = now or timezone.now()
    with transaction.atomic():
        locked = _lock_due(binding_pk, now)
        if locked is None:
            return None
        task, binding = locked
        advanced = _advance(binding, now)
        # タスクの削除・個人のタスクの持ち主の無効化では、記録も通知もしない
        if (
            advanced is None
            or task.deleted
            or (task.scope == TaskScope.PERSONAL and (task.owner is None or not task.owner.is_active))
        ):
            return None
        due, skipped = advanced
        key = f"{SCHEDULE_KEY_PREFIX}{due.isoformat()}"
        if TriggerReceipt.objects.filter(binding=binding, dedup_key=key).exists():
            return None
        return _receive(task, binding, due, skipped, key)


def _lock_due(binding_pk: int, now: datetime) -> tuple[TaskDefinition, TriggerBinding] | None:
    """タスク → 入口の順にロックし（タスクの削除・Webhookの受付と同じ順）、今も動かす予定かを確かめる"""
    task_pk = TriggerBinding.objects.filter(pk=binding_pk).values_list("task_id", flat=True).first()
    if task_pk is None:
        return None
    task = (
        TaskDefinition.objects.select_for_update(of=("self",))
        .select_related("owner", "department", "current_revision")
        .get(pk=task_pk)
    )
    binding = (
        TriggerBinding.objects.select_for_update(of=("self",))
        .select_related("current_revision__created_by")
        .get(pk=binding_pk)
    )
    if (
        binding.deleted
        or binding.suspended
        or not binding.is_schedule
        or binding.current_revision is None
        or binding.next_fire_at is None
        or binding.next_fire_at > now
    ):
        return None  # 同時に動かした・停止・削除・版の保存で予定が変わった
    return task, binding


def _advance(binding: TriggerBinding, now: datetime) -> tuple[datetime, int] | None:
    """次の予定時刻を進める。（過ぎた予定のうち最新のもの、それより前に飛ばした数）。式を読めなければ None"""
    assert binding.current_revision is not None and binding.next_fire_at is not None  # _lock_due() が確かめた
    try:
        spec = parse(binding.current_revision.schedule)
    except CronError:
        binding.next_fire_at = None
        binding.save(update_fields=["next_fire_at", "updated"])
        return None
    due, skipped = binding.next_fire_at, 0
    while skipped < MAX_SKIPPED_COUNT and (following := spec.next_after(due)) is not None and following <= now:
        due, skipped = following, skipped + 1
    binding.next_fire_at = spec.next_after(max(due, now))
    binding.save(update_fields=["next_fire_at", "updated"])
    return due, skipped


def _receive(task: TaskDefinition, binding: TriggerBinding, due: datetime, skipped: int, key: str) -> TriggerReceipt:
    """Runを始め、受付の記録を作る。始められなければ理由を残して知らせる"""
    revision = binding.current_revision
    assert revision is not None
    values = dict(revision.input_values or {})
    receipt = TriggerReceipt(
        binding=binding,
        binding_revision=revision,
        dedup_key=key,
        payload_sha256=_inputs_digest(values),
        payload_size=0,
        content_type="",
        scheduled_for=due,
        skipped=skipped,
    )
    if task.suspended:
        # 人が意図して止めているので、記録だけにして通知しない
        receipt.failure = _("タスクが停止中なので、動かしませんでした")
        receipt.save()
        return receipt
    actor = task.owner if task.scope == TaskScope.PERSONAL else system_user()
    try:
        receipt.run = start_task_run(
            task,
            inputs=values,
            actor=actor,
            launch=RunLaunch.SCHEDULE,
            scheduled_for=due,
            personal_connectors=task.scope != TaskScope.PERSONAL or revision.unattended_connectors,
        )
    except InvalidInputs as exc:
        # 項目は表示名で示す（通知と受付の履歴で読む人のため）
        definitions = task.current_revision.inputs if task.current_revision else []
        labels = {d["name"]: d.get("label") or d["name"] for d in definitions}
        details = "、".join(f"{labels.get(name, name)}：{message}" for name, message in exc.errors.items())
        receipt.failure = f"{exc}（{details}）" if details else str(exc)
    except CannotRun as exc:
        receipt.failure = str(exc)
    previous = (
        TriggerReceipt.objects.filter(binding=binding).order_by("-created", "-pk").values_list("failure", flat=True)
    ).first()
    receipt.save()
    # 同じ入口で同じ理由が続くときは、最初の1回だけ知らせる
    if receipt.failure and previous != receipt.failure:
        _notify_failure(task, binding, receipt)
    return receipt


def failure_recipients(task: TaskDefinition, binding: TriggerBinding) -> list:
    """始められなかったことを知らせる人：個人のタスクは本人、ほかは入口の今の版を保存した人（今もタスクを管理できる
    ときだけ）"""
    if task.scope == TaskScope.PERSONAL:
        user = task.owner
    else:
        user = binding.current_revision.created_by if binding.current_revision else None
    if user is None or not user.is_active or not task.can(user, TaskAction.MANAGE):
        return []
    return [user]


def _notify_failure(task: TaskDefinition, binding: TriggerBinding, receipt: TriggerReceipt) -> None:
    users = failure_recipients(task, binding)
    if not users:
        return
    Notification.objects.bulk_create(
        [
            Notification(
                user=user,
                receipt=receipt,
                task=task,
                event_type=NotificationEvent.SCHEDULE_FAILED,
                task_name=task.name,
                message=_("スケジュールの入口「%(name)s」で実行を始められませんでした：%(reason)s")
                % {"name": binding.name, "reason": receipt.failure},
            )
            for user in users
        ],
        ignore_conflicts=True,
    )
    for user in users:
        transaction.on_commit(partial(notify_notification, user.uid))
