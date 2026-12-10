"""スケジュールを今動かす（devtools/schedule.py。docs/development.md §6.4）"""

import json

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.utils import timezone

from devtools import schedule
from task.models import TriggerBinding, TriggerReceipt
from task.tests.test_schedule import fixture_manager, fixture_task, make_schedule  # noqa: F401  fixtureを使う
from user.factories import UserFactory

pytestmark = pytest.mark.django_db


def _fire(user, uid: str):
    request = RequestFactory().post(f"/api/dev/schedules/{uid}/fire/")
    request.user = user
    return schedule.fire(request, uid)


@pytest.mark.usefixtures("default_runtime")
def test_fires_now_through_the_schedule(manager, task):
    binding = make_schedule(task, manager, schedule="0 0 1 1 *")
    response = _fire(manager, binding.uid)
    assert response.status_code == 200
    body = json.loads(response.content)
    receipt = TriggerReceipt.objects.get(binding=binding)
    assert receipt.run is not None
    assert body == {"receipt": receipt.uid, "run": receipt.run.uid, "failure": ""}
    assert receipt.skipped == 0
    # 次の予定時刻は式のとおりに戻る
    binding.refresh_from_db()
    assert binding.next_fire_at is not None
    local = timezone.localtime(binding.next_fire_at)
    assert (local.month, local.day, local.hour) == (1, 1, 0)
    # 続けて動かしても、別の予定として受け付ける
    assert _fire(manager, binding.uid).status_code == 200
    assert TriggerReceipt.objects.filter(binding=binding).count() == 2


def test_only_task_managers_fire_schedules(manager, task):
    binding = make_schedule(task, manager)
    assert _fire(AnonymousUser(), binding.uid).status_code == 401
    assert _fire(UserFactory.create(), binding.uid).status_code == 404
    assert _fire(manager, "missing").status_code == 404
    TriggerBinding.objects.filter(pk=binding.pk).update(suspended=True)
    assert _fire(manager, binding.uid).status_code == 409
    assert not TriggerReceipt.objects.exists()


def test_only_post_is_accepted(manager, task):
    binding = make_schedule(task, manager)
    request = RequestFactory().get(f"/api/dev/schedules/{binding.uid}/fire/")
    request.user = manager
    assert schedule.fire(request, binding.uid).status_code == 405
