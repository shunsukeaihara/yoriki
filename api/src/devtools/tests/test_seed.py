"""確認用のデータ（seed_dev）とセッション（dev_session）"""

import io
import uuid

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, transaction

from connector.factories import ConnectorFactory, DatabaseConnectionFactory
from connector.models import Connector, OAuthApp, OAuthService, UserOAuthToken
from connector.oauth import personal_version, save_connection
from devtools import seed
from devtools.seed import Seeder, SeedError
from llm.factories import LLMConnectionFactory, ModelProfileFactory
from llm.models import LLMConnection, ModelProfile
from runtime.models import RuntimeProfile
from runtime.registry import ImageReference, InspectedImage
from skill.factories import SkillFactory
from skill.models import Skill, SkillAction, SkillDraft, SkillScope, SkillVersion
from task.checks import notifies_failure
from task.models import (
    TRIGGER_REVISION_FIELDS,
    TaskAction,
    TaskDefinition,
    TaskDefinitionRevision,
    TaskScope,
    TriggerBinding,
)
from user.factories import DepartmentFactory, UserFactory
from user.models import Department, DepartmentMembership, User
from utils.permissions import AppPermission

pytestmark = pytest.mark.django_db

DIGEST = "sha256:" + "d" * 64


def current(profile: ModelProfile | RuntimeProfile):
    assert profile.current_version is not None
    return profile.current_version


def counts() -> dict[str, int]:
    return {
        "users": User.objects.count(),
        "departments": Department.objects.count(),
        "connections": LLMConnection.objects.count(),
        "profiles": ModelProfile.objects.count(),
        "versions": sum(p.versions.count() for p in ModelProfile.objects.all()),
        "connectors": Connector.objects.count(),
        "tasks": TaskDefinition.objects.count(),
        "task_revisions": TaskDefinitionRevision.objects.count(),
        "skills": Skill.objects.count(),
        "skill_versions": SkillVersion.objects.count(),
    }


@pytest.fixture(name="seeder")
def fixture_seeder() -> Seeder:
    # ロールはPostgreSQLのクラスタで共有なので、テストごとに別の名前にする（テストのtransactionで消える）
    return Seeder(db_role=f"check_ro_{uuid.uuid4().hex[:8]}")


def test_seed_is_idempotent(seeder):
    seeder.run()
    before = counts()
    second = Seeder(db_role=seeder.db_role)
    second.run()
    assert counts() == before
    assert "モデル設定：偽モデル（seed_dev）（そのまま）" in second.lines
    assert "Connector：確認用DB（seed_dev）（全社。そのまま）" in second.lines
    assert "タスク：確認用のタスク（seed_dev）（check-member の個人のタスク。そのまま）" in second.lines
    assert "スケジュールの入口：確認用のスケジュール（seed_dev）（そのまま）" in second.lines
    assert "Skill：確認用のSkill（seed_dev）（確認用の部門（seed_dev）。そのまま）" in second.lines

    member, lead, admin, platform = (User.objects.get(username=u) for u, _, _ in seed.USERS)
    assert member.check_password(seed.DEFAULT_PASSWORD)
    assert not member.user_permissions.exists()
    member.refresh_from_db()
    assert not member.is_staff
    assert list(Department.objects.joined_by(member).values_list("name", flat=True)) == [seed.DEPARTMENT]
    assert lead.has_perm(AppPermission.PUBLISH_DEPARTMENT_SKILLS.perm)
    assert not lead.has_perm(AppPermission.PUBLISH_COMPANY_SKILLS.perm)
    assert admin.has_perm("connector.add_connector") and admin.has_perm("delivery.add_destination")
    assert all(Department.objects.joined_by(u).filter(name=seed.DEPARTMENT).exists() for u in (member, lead, admin))
    # 管理画面の確認用。部門と所属・監査ログを扱い、LLM等は見るだけ
    assert platform.has_perm("user.change_department") and platform.has_perm("auditlog.view_logentry")
    assert platform.has_perm("llm.view_llmconnection") and not platform.has_perm("llm.change_llmconnection")
    assert not platform.has_perm("user.change_user") and not platform.has_perm("user.view_ssoprovider")
    # 所属の付け外しの確認に使う、所属する人のいない部門
    other = Department.objects.get(name=seed.OTHER_DEPARTMENT, deleted=False)
    assert not DepartmentMembership.objects.filter(department=other, user__username__startswith="check-").exists()

    # 確認用の部門の公開済みのSkill（会話で使う。E2E）
    skill = Skill.objects.get(name=seed.SKILL, deleted=False)
    assert (skill.scope, skill.department, skill.created_by) == (SkillScope.DEPARTMENT, member_department(), admin)
    assert skill.can(member, SkillAction.USE)
    # 偽のLLMは文脈（使えるSkillの一覧）にある台本の語にも反応するので、説明・手順に [skill] 等を書かない
    assert "[" not in seed.SKILL_CONTENT["description"] + seed.SKILL_CONTENT["instructions"]
    assert skill.current_version is not None and skill.current_version.number == 1
    assert [(a.key, a.resource_version.read()) for a in skill.current_version.assets.all()] == [
        (seed.SKILL_ASSET_KEY, seed.SKILL_ASSET)
    ]

    fake = ModelProfile.objects.get(name="偽モデル（seed_dev）")
    assert fake.is_default
    assert current(fake).connection.base_url == seed.DEFAULT_LLM_URL
    reasoning = current(ModelProfile.objects.get(name="偽モデル・推論（seed_dev）"))
    assert reasoning.supports_reasoning and reasoning.effort_values == ["low", "medium", "high"]

    connector = Connector.objects.get(name=seed.CONNECTOR)
    assert connector.database_connection.username == seeder.db_role
    assert connector.database_connection.database == connection.settings_dict["NAME"]
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT name FROM {seed.SCHEMA}.vendors ORDER BY code")
        assert [row[0] for row in cursor.fetchall()] == ["A商事", "B物産", "C工業"]
        cursor.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", [seeder.db_role, f"{seed.SCHEMA}.invoices"])
        assert cursor.fetchone()[0]

    # 確認用の社員が手動実行できる個人のタスク（E2E）
    task = TaskDefinition.objects.get(name=seed.TASK)
    assert (task.scope, task.owner) == (TaskScope.PERSONAL, member)
    assert task.can(member, TaskAction.RUN) and not task.can(lead, TaskAction.RUN)
    assert task.current_revision is not None and task.current_revision.model_profile == fake
    assert [(i["name"], i["type"]) for i in task.current_revision.inputs] == [
        ("request", "string"),
        ("document", "file"),
    ]


def member_department() -> Department:
    return Department.objects.get(name=seed.DEPARTMENT, deleted=False)


def test_seed_restores_the_skill(seeder):
    """確認の途中で変えたSkill（中身を変えて公開した、停止した、Draftを開いた）を元に戻す"""
    seeder.database = False
    seeder.run()
    skill = Skill.objects.get(name=seed.SKILL, deleted=False)
    admin = skill.created_by
    draft = SkillDraft.open(skill, actor=admin)
    draft.revise(actor=admin, expected_revision=draft.revision, instructions="変えた手順")
    skill.publish_draft(draft.uid, actor=admin, expected_revision=draft.revision)
    skill.set_suspended(True, actor=admin)
    SkillDraft.open(skill, actor=admin)

    Seeder(database=False).run()
    skill.refresh_from_db()
    assert not skill.suspended
    assert not skill.drafts.exists()
    assert skill.current_version is not None
    assert (skill.current_version.number, skill.current_version.instructions) == (
        3,
        seed.SKILL_CONTENT["instructions"],
    )
    assert [a.key for a in skill.current_version.assets.all()] == [seed.SKILL_ASSET_KEY]


def test_seed_restores_the_task(seeder):
    """確認の途中で変えたタスク（中身を変えた、停止した）を元に戻す"""
    seeder.database = False
    seeder.run()
    task = TaskDefinition.objects.get(name=seed.TASK)
    assert task.current_revision is not None
    fields = {name: getattr(task.current_revision, name) for name in seed.TASK_FIELDS}
    task.revise(actor=task.owner, expected_version=1, **(fields | {"prompt_template": "変えた"}))
    task.set_suspended(True)

    Seeder(database=False).run()
    task.refresh_from_db()
    assert not task.suspended
    assert task.current_revision is not None
    assert (task.current_revision.number, task.current_revision.prompt_template) == (
        3,
        seed.TASK_CONTENT["prompt_template"],
    )


def test_seed_restores_the_schedule(seeder):
    """確認用のタスクのスケジュールの入口（失敗は本人の画面の通知へ）。変えた・停止したものを元に戻す"""
    seeder.database = False
    seeder.run()
    task = TaskDefinition.objects.get(name=seed.TASK)
    assert task.current_revision is not None and notifies_failure(task.current_revision)
    binding = TriggerBinding.objects.get(task=task, name=seed.SCHEDULE)
    assert binding.is_schedule and binding.next_fire_at is not None
    assert binding.current_revision is not None
    fields = {name: getattr(binding.current_revision, name) for name in TRIGGER_REVISION_FIELDS}
    binding.revise(actor=task.owner, expected_version=1, **(fields | {"schedule": "0 9 * * *"}))
    TriggerBinding.objects.filter(pk=binding.pk).update(suspended=True, next_fire_at=None)

    Seeder(database=False).run()
    binding.refresh_from_db()
    assert not binding.suspended and binding.next_fire_at is not None
    assert binding.current_revision is not None
    assert (binding.current_revision.number, binding.current_revision.schedule) == (3, "0 0 1 1 *")
    assert binding.current_revision.input_values == {"request": "スケジュールの確認"}


def test_seed_restores_changed_data(seeder):
    """確認の途中で変えたもの（無効にした、中身を変えた、permission・所属を足した）を元に戻す"""
    seeder.run()
    profile = ModelProfile.objects.get(name="偽モデル（seed_dev）")
    profile.revise(
        actor=profile.created_by,
        expected_version=1,
        **{name: getattr(profile.current_version, name) for name in seed.MODEL_FIELDS if name != "max_output_tokens"},
        max_output_tokens=10,
    )
    ModelProfile.objects.filter(pk=profile.pk).update(is_active=False)
    member = User.objects.get(username="check-member")
    member.user_permissions.add(seed._permission(AppPermission.PUBLISH_COMPANY_SKILLS))
    DepartmentMembership.objects.create(user=member, department=DepartmentFactory.create())
    User.objects.filter(pk=member.pk).update(is_staff=True)

    Seeder(db_role=seeder.db_role).run()
    profile.refresh_from_db()
    assert profile.is_active
    assert (current(profile).number, current(profile).max_output_tokens) == (3, 8_000)
    assert not member.user_permissions.exists()
    member.refresh_from_db()
    assert not member.is_staff
    assert list(Department.objects.joined_by(member).values_list("name", flat=True)) == [seed.DEPARTMENT]


def test_seed_makes_a_new_connection_for_another_url(seeder):
    """接続先は書き換えず、前の接続を消して新しい接続を作る（llm.models.LLMConnection）"""
    seeder.run()
    old = LLMConnection.objects.get(name=seed.FAKE_CONNECTION, deleted=False)
    Seeder(db_role=seeder.db_role, llm_url="http://127.0.0.1:9999/v1").run()
    old.refresh_from_db()
    new = LLMConnection.objects.get(name=seed.FAKE_CONNECTION, deleted=False)
    assert (old.deleted, old.base_url, new.base_url) == (True, seed.DEFAULT_LLM_URL, "http://127.0.0.1:9999/v1")
    assert current(ModelProfile.objects.get(name="偽モデル（seed_dev）")).connection == new


def test_seed_keeps_another_default_model(seeder):
    ModelProfileFactory.create(is_default=True)
    seeder.run()
    assert not ModelProfile.objects.get(name="偽モデル（seed_dev）").is_default


def test_seed_registers_runtime_profile(seeder, monkeypatch):
    def inspect(value):
        assert value == f"localhost:5001/yoriki-sandbox-docs@{DIGEST}"
        return InspectedImage(
            reference=ImageReference("localhost:5001", "yoriki-sandbox-docs", DIGEST),
            contract=2,
            platforms=["linux/arm64"],
            platform_digests={"linux/arm64": DIGEST},
            python_version="3.13.16",
            profile_label="docs",
        )

    monkeypatch.setattr(seed, "inspect_image", inspect)
    seeder.sandbox_image = f"localhost:5001/yoriki-sandbox-docs@{DIGEST}"
    seeder.database = False
    seeder.run()
    profile = RuntimeProfile.objects.get(name=seed.RUNTIME_PROFILE)
    assert profile.is_default
    assert current(profile).image_repository == "localhost:5001/yoriki-sandbox-docs"
    # 管理画面で変えた資源の上限は残す
    version = profile.current_version
    fields = {name: getattr(version, name) for name in seed.RUNTIME_FIELDS} | {"memory_mb": 4096}
    profile.revise(actor=profile.created_by, expected_version=1, **fields)
    Seeder(sandbox_image=seeder.sandbox_image, database=False).run()
    profile.refresh_from_db()
    assert (current(profile).number, current(profile).memory_mb) == (2, 4096)


def test_commands_need_debug(settings):
    settings.DEBUG = False
    for name in ("seed_dev", "fake_llm"):
        with pytest.raises(CommandError, match="YORIKI_DEBUG"):
            call_command(name)
    with pytest.raises(CommandError, match="YORIKI_DEBUG"):
        call_command("dev_session", "check-member")


def test_seed_dev_dry_run_changes_nothing(settings):
    settings.DEBUG = True
    out = io.StringIO()
    call_command("seed_dev", "--dry-run", "--skip-database", stdout=out)
    assert "ユーザー：check-member（確認用の社員。作成）" in out.getvalue()
    assert not User.objects.filter(username="check-member").exists()

    call_command("seed_dev", "--skip-database", stdout=io.StringIO())
    assert User.objects.filter(username="check-member").exists()
    assert not Connector.objects.exists()


def test_dev_session(settings):
    settings.DEBUG = True
    call_command("seed_dev", "--skip-database", stdout=io.StringIO())
    out = io.StringIO()
    call_command("dev_session", "check-lead@example.co.jp", stdout=out)
    name, key = out.getvalue().strip().split("=", 1)
    assert name == settings.SESSION_COOKIE_NAME
    assert SessionStore(session_key=key).get("_auth_user_id") == str(User.objects.get(username="check-lead").pk)
    with pytest.raises(CommandError):
        call_command("dev_session", "nobody")


def test_seed_keeps_sessions(seeder, settings):
    """同じパスワードで流し直しても、作ったセッションは有効なまま"""
    seeder.database = False
    seeder.run()
    before = User.objects.get(username="check-member").get_session_auth_hash()
    Seeder(database=False).run()
    assert User.objects.get(username="check-member").get_session_auth_hash() == before


def test_check_role_reads_only_the_check_tables(seeder):
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {seed.SCHEMA}")
        cursor.execute(f"CREATE TABLE {seed.SCHEMA}.private_notes (body text)")
    seeder.run()
    with connection.cursor() as cursor:
        cursor.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", [seeder.db_role, f"{seed.SCHEMA}.private_notes"])
        assert cursor.fetchone() == (False,)


def test_seed_stops_on_data_it_did_not_make(seeder):
    """同じ名前で seed_dev が作ったものでないデータは、書き換えずに止める"""
    other = UserFactory.create()
    for make in (
        lambda: UserFactory.create(username="check-admin", email="someone@example.co.jp"),
        lambda: LLMConnectionFactory.create(name=seed.FAKE_CONNECTION, created_by=other),
        lambda: ModelProfileFactory.create(name="偽モデル（seed_dev）", created_by=other),
        lambda: ConnectorFactory.create(name=seed.CONNECTOR, created_by=other),
        lambda: SkillFactory.create(
            scope=SkillScope.DEPARTMENT,
            department=Department.objects.get_or_create(name=seed.DEPARTMENT, deleted=False)[0],
            name=seed.SKILL,
            created_by=other,
        ),
    ):
        with transaction.atomic():
            made = make()
            with pytest.raises(SeedError, match="seed_dev が作ったものではありません"):
                Seeder(db_role=seeder.db_role).run()
            transaction.set_rollback(True)
        assert made is not None


def test_seed_stops_on_a_role_it_did_not_make(seeder):
    """ロールはクラスタで共有なので、印のない同じ名前のロールのパスワードは変えない"""
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {seeder.db_role} LOGIN")
    with pytest.raises(SeedError, match=seeder.db_role):
        seeder.run()


def test_seed_stops_on_a_connection_it_did_not_make(seeder):
    seeder.run()
    other = DatabaseConnectionFactory.create()
    Connector.objects.filter(name=seed.CONNECTOR).update(connection=other)
    with pytest.raises(SeedError, match="接続先"):
        Seeder(db_role=seeder.db_role).run()


@pytest.mark.parametrize(
    ("service", "name", "description"),
    [
        (OAuthService.GOOGLE, "Google Drive", "自分のGoogle Drive"),
        (OAuthService.MICROSOFT, "OneDrive・SharePoint", "自分のOneDrive"),
    ],
)
def test_seed_fake_oauth_app_resets_the_member_connection(service, name, description):
    """偽の連携先を登録し、確認用の社員の接続を切って、個人Connectorの名前と説明を戻す"""
    Seeder(database=False).run()
    assert not OAuthApp.objects.exists()
    Seeder(database=False, fake_oauth=True).run()
    app = OAuthApp.objects.get(service=service)
    assert app.client_id == seed.OAUTH_APPS[service][0]
    assert app.allows_email("check-member@example.co.jp")
    member = User.objects.get(username=seed.OAUTH_USER)
    # 接続して、個人Connectorの名前と説明を変え、連携先を無効にする（E2Eの途中で止まったとき等）
    save_connection(member, app, account_email=member.email, access_token="a", refresh_token="r", scopes=[])
    connector = Connector.objects.get(owner=member)
    connector.name = "変えた名前"
    connector.save(update_fields=["name"])
    connector.revise(
        actor=member, expected_version=connector.version_number, **personal_version(description="変えた説明")
    )
    OAuthApp.objects.update(is_active=False)
    seeder = Seeder(database=False, fake_oauth=True)
    seeder.run()
    assert any("接続を切りました" in line for line in seeder.lines)
    assert not UserOAuthToken.objects.filter(user=member).exists()
    connector.refresh_from_db()
    assert connector.name == name
    assert connector.current_version is not None
    assert connector.current_version.description.startswith(description)
    assert not OAuthApp.objects.filter(is_active=False).exists()
    # もう一度流しても同じ
    number = connector.version_number
    Seeder(database=False, fake_oauth=True).run()
    connector.refresh_from_db()
    assert connector.version_number == number
    assert OAuthApp.objects.count() == 2


def test_seed_stops_on_an_oauth_app_it_did_not_make():
    Seeder(database=False).run()
    OAuthApp.objects.create(
        service=OAuthService.GOOGLE, client_id="real", client_secret="s", created_by=UserFactory.create()
    )
    with pytest.raises(SeedError, match="連携先"):
        Seeder(database=False, fake_oauth=True).run()
