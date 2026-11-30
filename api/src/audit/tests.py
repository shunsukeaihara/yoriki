"""監査ログの画面のAPI（design.md §8、authorization.md §7.3）"""

import csv
import io
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from auditlog.context import set_actor
from auditlog.models import LogEntry
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType

from conversation.factories import ConversationFactory
from user.factories import DepartmentFactory, UserFactory, grant
from user.models import Department, DepartmentMembership

from . import csv_export

pytestmark = pytest.mark.django_db

LOGS = "/api/v1/audit_logs/"
EXPORT = f"{LOGS}export/"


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
        target.groups.remove(group)
        res = api_client.get(LOGS, {"object_pk": str(target.pk), "action": "update"})
        removed = next(c for c in res.data["results"][0]["changes"] if c["field"] == "groups")
        assert (removed["operation"], removed["objects"]) == ("delete", ["テストの役割"])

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


class TestDisplay:
    def test_foreign_keys_show_current_name_and_id(self, api_client, viewer, django_assert_max_num_queries):
        dept = DepartmentFactory.create(name="営業部")
        members = [UserFactory.create(display_name=f"利用者{i}") for i in range(3)]
        for member in members:
            DepartmentMembership.objects.create(department=dept, user=member)
        dept.name = "営業本部"
        dept.save()
        api_client.force_login(viewer)
        # 外部キーの表示名はページの分をまとめて引く（記録の件数で問合せが増えない）
        with django_assert_max_num_queries(8):
            res = api_client.get(LOGS, {"content_type": "user.departmentmembership"})
        assert len(res.data["results"]) == 3
        for item in res.data["results"]:
            changes = {c["field"]: c for c in item["changes"]}
            # 表示名は記録した時点ではなく今のもの
            assert changes["department"]["new"] == f"営業本部（{dept.pk}）"
            assert changes["department"]["old"] is None
        users = {c["new"] for item in res.data["results"] for c in item["changes"] if c["field"] == "user"}
        assert users == {f"{m.display_name}（{m.pk}）" for m in members}

    def test_deleted_reference_shows_id_only(self, api_client, viewer):
        dept = DepartmentFactory.create()
        member = UserFactory.create()
        DepartmentMembership.objects.create(department=dept, user=member)
        pk = member.pk
        DepartmentMembership.objects.filter(user=member).delete()
        member.delete()
        api_client.force_login(viewer)
        item = api_client.get(LOGS, {"content_type": "user.departmentmembership", "action": "create"}).data["results"][
            0
        ]
        assert next(c for c in item["changes"] if c["field"] == "user")["new"] == str(pk)

    def test_booleans_in_japanese(self, api_client, viewer):
        dept = DepartmentFactory.create()
        dept.deleted = True
        dept.save()
        api_client.force_login(viewer)
        item = api_client.get(LOGS, {"object_pk": str(dept.pk), "action": "update"}).data["results"][0]
        change = next(c for c in item["changes"] if c["field"] == "deleted")
        assert (change["old"], change["new"]) == ("いいえ", "はい")


class TestFilter:
    def test_by_content_type(self, api_client, viewer):
        DepartmentFactory.create()
        Group.objects.create(name="g")
        api_client.force_login(viewer)
        res = api_client.get(LOGS, {"content_type": "user.department", "page_size": 100})
        assert {i["content_type"] for i in res.data["results"]} == {"user.department"}
        assert api_client.get(LOGS, {"content_type": "nothing"}).data["results"] == []

    def test_by_action_and_object_pk(self, api_client, viewer):
        dept = DepartmentFactory.create()
        dept.name = "変えた名前"
        dept.save()
        other = DepartmentFactory.create()
        api_client.force_login(viewer)
        res = api_client.get(LOGS, {"object_pk": str(dept.pk), "content_type": "user.department"})
        assert len(res.data["results"]) == 2
        res = api_client.get(LOGS, {"object_pk": str(dept.pk), "action": "update"})
        assert [i["action"] for i in res.data["results"]] == ["update"]
        res = api_client.get(LOGS, {"action": "create", "content_type": "user.department", "page_size": 100})
        assert {i["action"] for i in res.data["results"]} == {"create"}
        assert str(_entries_of(other).get().pk) in _ids(res)
        # 参照（access）の記録は作らないので選べない
        assert api_client.get(LOGS, {"action": "access"}).status_code == 400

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


def _read_csv(res) -> list[list[str]]:
    body = b"".join(res.streaming_content).decode("utf-8")
    assert body.startswith("\ufeff")
    return list(csv.reader(io.StringIO(body.removeprefix("\ufeff"))))


class TestExport:
    def test_permission(self, api_client, app_user):
        api_client.force_login(app_user)
        assert api_client.get(EXPORT).status_code == 403

    def test_rows_follow_filters(self, api_client, viewer, other_user, settings):
        settings.TIME_ZONE = "Asia/Tokyo"
        with set_actor(other_user):
            dept = DepartmentFactory.create(name="=SUM(A1)")
            dept.name = "営業本部"
            dept.save()
        DepartmentFactory.create()
        _entries_of(dept).update(timestamp=datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC))
        api_client.force_login(viewer)
        res = api_client.get(EXPORT, {"object_pk": str(dept.pk), "content_type": "user.department"})
        assert res.status_code == 200
        assert res["Content-Type"] == "text/csv; charset=utf-8"
        assert res["Content-Disposition"].startswith('attachment; filename="audit_logs_')
        header, *rows = _read_csv(res)
        assert header == csv_export.header()
        assert len(rows) == 2
        updated = next(r for r in rows if r[1] == "変更")
        assert updated[0] == "2026-11-01 09:00:00"
        assert updated[2] == str(Department._meta.verbose_name)
        assert updated[4] == str(dept.pk)
        assert updated[5:7] == [other_user.display_name, other_user.email]
        verbose = Department._meta.get_field("name").verbose_name
        assert f"{verbose}：=SUM(A1) → 営業本部" in updated[8].split("\n")
        created = next(r for r in rows if r[1] == "作成")
        # 利用者が書いた値が式として動かないよう、先頭に ' を付ける
        assert created[3] == "'=SUM(A1)"

    def test_system_actor(self, api_client, viewer):
        dept = DepartmentFactory.create()
        api_client.force_login(viewer)
        _header, row = _read_csv(api_client.get(EXPORT, {"object_pk": str(dept.pk), "content_type": "user.department"}))
        assert row[5:7] == ["システム", ""]

    def test_over_limit(self, api_client, viewer, monkeypatch):
        monkeypatch.setattr(csv_export, "EXPORT_LIMIT", 1)
        DepartmentFactory.create()
        DepartmentFactory.create()
        api_client.force_login(viewer)
        res = api_client.get(EXPORT, {"content_type": "user.department"})
        assert res.status_code == 400
