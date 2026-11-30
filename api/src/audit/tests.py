"""監査ログの画面のAPI（design.md §8、authorization.md §7.3）"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from auditlog.context import set_actor
from auditlog.models import LogEntry
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType

from conversation.factories import ConversationFactory
from user.factories import DepartmentFactory, UserFactory, grant
from user.models import Department

pytestmark = pytest.mark.django_db

LOGS = "/api/v1/audit_logs/"


@pytest.fixture(name="viewer")
def fixture_viewer(db):
    return grant(UserFactory.create(), "auditlog.view_logentry")


def _entries_of(obj) -> LogEntry:
    return LogEntry.objects.get_for_object(obj)


def _ids(res) -> list[str]:
    return [item["id"] for item in res.data["results"]]


class TestPermission:
    def test_only_holders_of_view_logentry_can_see(self, api_client, app_user, viewer):
        DepartmentFactory.create()
        api_client.force_login(app_user)
        assert api_client.get(LOGS).status_code == 403
        assert api_client.get(f"{LOGS}content_types/").status_code == 403
        assert api_client.get(f"{LOGS}actors/").status_code == 403
        api_client.force_login(viewer)
        assert api_client.get(LOGS).status_code == 200

    def test_not_logged_in(self, api_client):
        assert api_client.get(LOGS).status_code == 401

    def test_read_only(self, api_client, viewer):
        dept = DepartmentFactory.create()
        entry = _entries_of(dept).get()
        api_client.force_login(viewer)
        assert api_client.delete(f"{LOGS}{entry.pk}/").status_code == 404
        assert api_client.post(LOGS, {}, format="json").status_code == 405


class TestList:
    def test_shows_all_entries_with_changes(self, api_client, viewer, other_user):
        with set_actor(other_user):
            dept = DepartmentFactory.create(name="営業部")
            dept.name = "営業本部"
            dept.save()
        api_client.force_login(viewer)
        res = api_client.get(LOGS, {"content_type": "user.department"})
        assert res.status_code == 200
        updated, created = res.data["results"]
        assert created["action"] == "create"
        assert updated["action"] == "update"
        assert updated["content_type"] == "user.department"
        assert updated["content_type_name"] == str(Department._meta.verbose_name)
        assert updated["object_pk"] == str(dept.pk)
        assert updated["object_repr"] == str(dept)
        assert updated["actor"]["id"] == other_user.uid
        assert updated["actor_email"] == other_user.email
        name = next(c for c in updated["changes"] if c["field"] == "name")
        assert name == {
            "field": "name",
            "verbose_name": str(Department._meta.get_field("name").verbose_name),
            "old": "営業部",
            "new": "営業本部",
            "operation": None,
            "objects": [],
        }

    def test_m2m_changes(self, api_client, viewer, other_user):
        group = Group.objects.create(name="テストの役割")
        target = UserFactory.create()
        target.groups.add(group)
        api_client.force_login(viewer)
        res = api_client.get(LOGS, {"content_type": "user.user"})
        change = next(c for item in res.data["results"] for c in item["changes"] if c["field"] == "groups")
        assert change["operation"] == "add"
        assert change["objects"] == ["テストの役割"]
        assert change["old"] is None and change["new"] is None

    def test_datetimes_in_platform_timezone_and_no_reverse_relations(self, api_client, viewer, settings, app_user):
        settings.TIME_ZONE = "Asia/Tokyo"
        conversation = ConversationFactory.create(owner=app_user)
        conversation.archived = datetime(2026, 11, 1, 15, 0, 0, tzinfo=UTC)
        conversation.save()
        api_client.force_login(viewer)
        created, updated = sorted(
            api_client.get(LOGS, {"content_type": "conversation.conversation"}).data["results"],
            key=lambda i: int(i["id"]),
        )
        # 逆向きの関連（messages・runs 等）は出さない
        assert not {"messages", "runs"} & {c["field"] for c in created["changes"]}
        archived = next(c for c in updated["changes"] if c["field"] == "archived")
        assert archived["new"] == "2026-11-02 00:00:00"

    def test_deleted_actor_keeps_email(self, api_client, viewer):
        actor = UserFactory.create()
        with set_actor(actor):
            DepartmentFactory.create()
        email = actor.email
        LogEntry.objects.filter(actor=actor).update(actor=None)  # ユーザーを消した後の形（SET_NULL）
        api_client.force_login(viewer)
        item = api_client.get(LOGS, {"content_type": "user.department"}).data["results"][0]
        assert item["actor"] is None
        assert item["actor_email"] == email


class TestFilter:
    def test_by_content_type(self, api_client, viewer):
        DepartmentFactory.create()
        Group.objects.create(name="g")
        api_client.force_login(viewer)
        res = api_client.get(LOGS, {"content_type": "user.department", "page_size": 100})
        assert {i["content_type"] for i in res.data["results"]} == {"user.department"}
        assert api_client.get(LOGS, {"content_type": "nothing"}).data["results"] == []

    def test_by_actor_and_system(self, api_client, viewer, other_user):
        with set_actor(other_user):
            by_user = DepartmentFactory.create()
        by_system = DepartmentFactory.create()
        api_client.force_login(viewer)
        res = api_client.get(LOGS, {"actor": other_user.uid, "page_size": 100})
        assert _ids(res) == [str(_entries_of(by_user).get().pk)]
        res = api_client.get(LOGS, {"actor": "system", "content_type": "user.department", "page_size": 100})
        assert str(_entries_of(by_system).get().pk) in _ids(res)
        assert str(_entries_of(by_user).get().pk) not in _ids(res)

    def test_by_period_in_platform_timezone(self, api_client, viewer, settings):
        settings.TIME_ZONE = "Asia/Tokyo"
        before, first, last, after = (DepartmentFactory.create() for _ in range(4))

        tokyo = ZoneInfo("Asia/Tokyo")

        def at(obj, when: datetime):
            _entries_of(obj).update(timestamp=when)

        # 日本時間の 11/1 0:00 〜 11/2 23:59:59 が対象
        at(before, datetime(2026, 10, 31, 23, 59, 59, tzinfo=tokyo))
        at(first, datetime(2026, 11, 1, 0, 0, 0, tzinfo=tokyo))
        at(last, datetime(2026, 11, 2, 23, 59, 59, tzinfo=tokyo))
        at(after, datetime(2026, 11, 3, 0, 0, 0, tzinfo=tokyo))
        api_client.force_login(viewer)
        res = api_client.get(
            LOGS,
            {"content_type": "user.department", "timestamp_from": "2026-11-01", "timestamp_to": "2026-11-02"},
        )
        assert _ids(res) == [str(_entries_of(last).get().pk), str(_entries_of(first).get().pk)]


class TestChoices:
    def test_content_types_are_registered_models(self, api_client, viewer):
        api_client.force_login(viewer)
        res = api_client.get(f"{LOGS}content_types/")
        values = [i["value"] for i in res.data]
        assert "user.department" in values
        assert "conversation.conversation" in values
        # 登録していないModel（LogEntry自身など）は出さない
        assert "auditlog.logentry" not in values
        assert ContentType.objects.filter(app_label="auditlog").exists()

    def test_actors_include_inactive_users_and_search(self, api_client, viewer):
        inactive = UserFactory.create(is_active=False, display_name="退職した人")
        UserFactory.create(display_name="ほかの人")
        api_client.force_login(viewer)
        res = api_client.get(f"{LOGS}actors/", {"search": "退職"})
        assert [u["id"] for u in res.data["results"]] == [inactive.uid]
