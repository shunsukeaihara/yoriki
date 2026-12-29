"""確認用のデータ。何度流しても同じ状態になるように、自分で作ったものを名前で探して揃える（docs/development.md §6.1）。

名前には「（seed_dev）」等を付けてほかのデータと重ならないようにし、その名前のものを自分のものとして扱う。作成者を
持つもの（LLMの接続・モデル設定・Runtime Profile・Connectorとその接続先）は、作成者（確認用の全社の担当）も確かめ、
違えば止める。タスクは確認用の社員の個人のタスクなので、持ち主と名前で探す。ロールはクラスタで共有なので、印（コメント）のないものは使わない。
本番の設定では作らない（管理コマンドは DEBUG のときだけ動く）。パスワード等は確認用の固定の値
"""

import io
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from django.contrib.auth.models import Permission
from django.db import connection, models, transaction
from psycopg import sql

from connector.models import VERSION_FIELDS as CONNECTOR_FIELDS
from connector.models import (
    Connector,
    ConnectorScope,
    DatabaseConnection,
    OAuthApp,
    OAuthService,
    TLSMode,
    UserOAuthToken,
)
from connector.oauth import DEFAULT_DESCRIPTIONS, DEFAULT_NAMES, personal_version
from delivery.models import Destination, NotifyEvent
from llm.models import VERSION_FIELDS as MODEL_FIELDS
from llm.models import LLMConnection, ModelProfile, ModelProfileVersion, ProviderKind
from plugin import builtin
from runtime.models import VERSION_FIELDS as RUNTIME_FIELDS
from runtime.models import RuntimeProfile, RuntimeProfileVersion
from runtime.registry import inspect_image
from skill.models import CONTENT_FIELDS as SKILL_FIELDS
from skill.models import Skill, SkillAssetRole, SkillDraft, SkillScope
from task.models import REVISION_FIELDS as TASK_FIELDS
from task.models import (
    SCHEDULE_TRIGGER,
    TRIGGER_REVISION_FIELDS,
    TaskDefinition,
    TaskDefinitionRevision,
    TaskInputType,
    TaskScope,
    TriggerBinding,
    TriggerBindingRevision,
)
from user.models import Department, DepartmentMembership, User
from utils.permissions import AppPermission, to_perm_str

DEFAULT_PASSWORD = "yoriki-check"
# seed_dev が作ったロールの印（コメント）。ロールはPostgreSQLのクラスタで共有なので、印のあるものだけを使う
MARK = "yoriki seed_dev"
DEFAULT_LLM_URL = "http://127.0.0.1:8765/v1"
# つながらない接続先（discardのポート）。再試行の後のモデルの切り替えを確かめる
UNREACHABLE_LLM_URL = "http://127.0.0.1:9/v1"

DEPARTMENT = "確認用の部門（seed_dev）"
# 所属する人のいない部門。所属の付け外しの確認（E2Eの管理画面）で、確認用のユーザーを足して外す
OTHER_DEPARTMENT = "確認用の別の部門（seed_dev）"
CRUD = ("view", "add", "change", "delete")
# （username、表示名、permission）。Groupは手元で消されていることがあるので使わず、permissionを直接付ける
USERS: tuple[tuple[str, str, tuple[AppPermission | str, ...]], ...] = (
    ("check-member", "確認用の社員", ()),
    (
        "check-lead",
        "確認用の部門の担当",
        (
            AppPermission.EDIT_DEPARTMENT_SKILLS,
            AppPermission.PUBLISH_DEPARTMENT_SKILLS,
            AppPermission.MANAGE_DEPARTMENT_TASKS,
        ),
    ),
    (
        "check-admin",
        "確認用の全社の担当",
        (
            AppPermission.MANAGE_ALL_DEPARTMENTS,
            AppPermission.EDIT_DEPARTMENT_SKILLS,
            AppPermission.PUBLISH_DEPARTMENT_SKILLS,
            AppPermission.EDIT_COMPANY_SKILLS,
            AppPermission.PUBLISH_COMPANY_SKILLS,
            AppPermission.MANAGE_DEPARTMENT_TASKS,
            AppPermission.MANAGE_COMPANY_TASKS,
            *(f"connector.{action}_connector" for action in CRUD),
            *(f"connector.{action}_databaseconnection" for action in CRUD),
            "task.view_triggerbinding",
            *(f"delivery.{action}_destination" for action in CRUD),
        ),
    ),
    (
        # 管理画面の確認（E2E）。基盤の管理のうち、seed_dev のものを見ることと、部門と所属・監査ログだけ
        "check-platform",
        "確認用の基盤の担当",
        (
            "llm.view_llmconnection",
            "llm.view_modelprofile",
            "runtime.view_runtimeprofile",
            "connector.view_connector",
            "connector.view_databaseconnection",
            "user.view_user",
            "user.view_department",
            "user.change_department",
            "auditlog.view_logentry",
        ),
    ),
)
ACTOR = "check-admin"  # 確認用のデータの作成者

FAKE_CONNECTION = "偽LLM（seed_dev）"
UNREACHABLE_CONNECTION = "つながらないLLM（seed_dev）"
MODEL_COMMON = {
    "max_input_tokens": 128_000,
    "max_output_tokens": 8_000,
    "supports_tools": True,
    "supports_images": True,
}
# （名前、接続、版の項目）
MODELS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("偽モデル（seed_dev）", FAKE_CONNECTION, {"model_name": "fake"}),
    (
        "偽モデル・推論（seed_dev）",
        FAKE_CONNECTION,
        {
            "model_name": "fake-reasoning",
            "supports_reasoning": True,
            "effort_values": ["low", "medium", "high"],
            "default_effort": "medium",
        },
    ),
    ("つながらないモデル（seed_dev）", UNREACHABLE_CONNECTION, {"model_name": "fake"}),
)

RUNTIME_PROFILE = "文書処理（seed_dev）"

# 確認用の社員の個人のタスク。依頼に偽のLLMの台本の語（[long] 等）を書いて動きを選ぶ（E2Eの手動実行）
TASK = "確認用のタスク（seed_dev）"
TASK_OWNER = "check-member"
TASK_MODEL = "偽モデル（seed_dev）"
TASK_CONTENT: dict[str, Any] = {
    "description": "確認用のタスクです。依頼に偽のLLMの台本の語を書くと、その動きをします",
    "prompt_template": "確認用のタスクの依頼です：{{ inputs.request }}\n資料：{{ inputs.document }}",
    "inputs": [
        {
            "name": "request",
            "label": "依頼",
            "type": TaskInputType.STRING,
            "required": True,
            "description": "",
            "choices": [],
            "max_length": 200,
        },
        {
            "name": "document",
            "label": "資料",
            "type": TaskInputType.FILE,
            "required": False,
            "description": "",
            "choices": [],
            "max_length": None,
        },
    ],
}

# 確認用のタスクのスケジュールの入口。年1回で、E2Eは開発用の口で今動かす（docs/development.md §6.4）
SCHEDULE = "確認用のスケジュール（seed_dev）"
SCHEDULE_CONTENT: dict[str, Any] = {
    "schedule": "0 0 1 1 *",
    "input_values": {"request": "スケジュールの確認"},
    "unattended_connectors": False,
}

# 確認用の部門のSkill（公開済み）。会話で `/` で指定し、偽のLLMの [skill] で資料を読む（E2E）
SKILL = "確認用のSkill（seed_dev）"
SKILL_CONTENT: dict[str, Any] = {
    "description": "確認用のSkillです。取引先の確認の手順を資料に持ちます",
    "instructions": "取引先の確認の手順は、資料 vendors の手順のとおりに進めてください。",
    "tools": ["read"],
    "requires": [],
    "input_schema": None,
    "output_schema": None,
    "connectors": [],
    "is_sensitive": False,
}
SKILL_ASSET_KEY = "vendors"
SKILL_ASSET_NAME = "取引先の確認の手順.md"
SKILL_ASSET = (
    "# 取引先の確認の手順（seed_dev）\n\n1. 取引先コードで台帳を引く。\n2. インボイスの登録番号を確かめる。\n"
).encode()

DB_CONNECTION = "確認用DBの接続（seed_dev）"
CONNECTOR = "確認用DB（seed_dev）"
SCHEMA = "devtools_check"
DB_ROLE = "devtools_check_ro"
DB_ROLE_PASSWORD = "check-ro-pass"
VENDORS = (("V001", "A商事", "T1000000000001"), ("V002", "B物産", "T1000000000002"), ("V003", "C工業", ""))
INVOICES = (
    (1, "V001", "2026-10", 110000),
    (2, "V002", "2026-10", 55000),
    (3, "V001", "2026-11", 132000),
)
TABLES = [
    {
        "schema": SCHEMA,
        "name": "vendors",
        "description": "取引先の台帳",
        "columns": {"code": "取引先コード", "name": "取引先名", "invoice_number": "インボイスの登録番号"},
    },
    {
        "schema": SCHEMA,
        "name": "invoices",
        "description": "請求の記録",
        "columns": {"vendor_code": "取引先コード", "month": "請求の月（YYYY-MM）", "amount": "税込の金額（円）"},
    },
]


# 偽の連携先（devtools/fake_oauth.py）。YORIKI_DEV_FAKE_OAUTH=true のときだけ登録する。サービスごとの、client IDと、
# 自社のアカウントの決め方（Googleはドメイン、Microsoftはテナント）
OAUTH_DOMAIN = "example.co.jp"
OAUTH_CLIENT_SECRET = "seed-dev-fake-secret"
OAUTH_APPS: dict[OAuthService, tuple[str, dict[str, str]]] = {
    OAuthService.GOOGLE: ("seed-dev-fake-google", {"hosted_domain": OAUTH_DOMAIN}),
    OAuthService.MICROSOFT: ("seed-dev-fake-microsoft", {"tenant_id": "5eed0000-0000-4000-8000-000000000001"}),
}
OAUTH_USER = "check-member"


class SeedError(Exception):
    """同じ名前で、seed_dev が作ったものでないデータがある"""


@dataclass
class Seeder:
    password: str = DEFAULT_PASSWORD
    llm_url: str = DEFAULT_LLM_URL
    sandbox_image: str = ""
    database: bool = True
    fake_oauth: bool = False
    db_role: str = DB_ROLE
    lines: list[str] = field(default_factory=list)

    def run(self) -> list[str]:
        """確認用のデータを作るか揃え、何をしたかの行を返す。transactionは呼び出し元が持つ"""
        department = self._department(DEPARTMENT)
        self._department(OTHER_DEPARTMENT)
        users = {username: self._user(username, label, perms, department) for username, label, perms in USERS}
        actor = users[ACTOR]
        connections = {
            FAKE_CONNECTION: self._llm_connection(FAKE_CONNECTION, self.llm_url, actor, timeout=60),
            UNREACHABLE_CONNECTION: self._llm_connection(UNREACHABLE_CONNECTION, UNREACHABLE_LLM_URL, actor, timeout=5),
        }
        profiles = {
            name: self._model_profile(name, connections[connection_name], fields, actor)
            for name, connection_name, fields in MODELS
        }
        if self.sandbox_image:
            self._runtime_profile(actor)
        else:
            self._log("Runtime Profile", "飛ばしました（--sandbox-image で指定すると登録します）")
        if self.database:
            self._check_schema()
            self._connector(actor)
        task = self._task(users[TASK_OWNER], profiles[TASK_MODEL])
        self._schedule(task, users[TASK_OWNER])
        self._skill(department, actor)
        if self.fake_oauth:
            for service in OAUTH_APPS:
                self._oauth_app(service, actor, users[OAUTH_USER])
        else:
            self._log(
                "個人Connectorの連携先",
                "飛ばしました（YORIKI_DEV_FAKE_OAUTH=true で偽のGoogle・Microsoftを登録します）",
            )
        return self.lines

    def _log(self, kind: str, message: str) -> None:
        self.lines.append(f"{kind}：{message}")

    def _department(self, name: str) -> Department:
        department, created = Department.objects.get_or_create(name=name, deleted=False)
        self._log("部門", f"{name}（{'作成' if created else 'あり'}）")
        return department

    def _user(self, username: str, label: str, perms: Iterable[AppPermission | str], department: Department) -> User:
        email = f"{username}@example.co.jp"
        user, created = User.objects.get_or_create(username=username, defaults={"email": email, "display_name": label})
        if not created and (user.email != email or user.is_superuser or user.is_system):
            raise SeedError(f"ユーザー {username} は seed_dev が作ったものではありません（{user.email}）")
        user.display_name = label
        user.is_active = True
        user.is_staff = False
        if not user.check_password(self.password):
            # 同じパスワードで設定し直すと、作ったセッション（dev_session、ブラウザ）が無効になる
            user.set_password(self.password)
        user.save()
        user.user_permissions.set([_permission(p) for p in perms])
        user.groups.clear()
        # 所属も権限の軸なので、確認用の部門だけにする（authorization.md §4）
        DepartmentMembership.objects.filter(user=user).exclude(department=department).delete()
        DepartmentMembership.objects.get_or_create(department=department, user=user)
        self._log("ユーザー", f"{username}（{label}。{'作成' if created else '揃えました'}）")
        return user

    def _llm_connection(self, name: str, url: str, actor: User, *, timeout: int) -> LLMConnection:
        conn = _own(LLMConnection, name, actor)
        if conn is not None and conn.base_url != url:
            # 接続先は作った後に変えない（llm.models.LLMConnection）。前の接続は消して、新しい接続を作る
            conn.deleted = True
            conn.save(update_fields=["deleted", "updated"])
            conn = None
        if conn is None:
            conn = LLMConnection.objects.create(
                name=name, kind=ProviderKind.LOCAL, base_url=url, api_key="", timeout_seconds=timeout, created_by=actor
            )
            self._log("LLMの接続", f"{name}（{url}。作成）")
            return conn
        conn.timeout_seconds = timeout
        conn.is_active = True
        conn.save(update_fields=["timeout_seconds", "is_active", "updated"])
        self._log("LLMの接続", f"{name}（{url}。揃えました）")
        return conn

    def _model_profile(self, name: str, conn: LLMConnection, fields: dict[str, Any], actor: User) -> ModelProfile:
        content = _version_fields(ModelProfileVersion, MODEL_FIELDS, MODEL_COMMON | fields | {"connection": conn})
        profile = _own(ModelProfile, name, actor)
        if profile is None:
            profile = ModelProfile.create_with_version(
                name=name, actor=actor, change_reason="確認用（seed_dev）", **content
            )
            state = "作成"
        else:
            before = profile.current_version_id
            number = profile.current_version.number if profile.current_version else 0
            profile.revise(actor=actor, expected_version=number, change_reason="確認用（seed_dev）", **content)
            state = "そのまま" if profile.current_version_id == before else "新しい版"
        if not profile.is_active:
            profile.is_active = True
            profile.save(update_fields=["is_active", "updated"])
        if not ModelProfile.objects.filter(deleted=False, is_default=True).exists():
            profile.make_default()
            state += "。既定にしました"
        self._log("モデル設定", f"{name}（{state}）")
        return profile

    def _runtime_profile(self, actor: User) -> None:
        profile = _own(RuntimeProfile, RUNTIME_PROFILE, actor)
        inspected = inspect_image(self.sandbox_image)
        image = {
            "image_repository": inspected.reference.repository,
            "image_digest": inspected.reference.digest,
            "contract": inspected.contract,
            "platforms": inspected.platforms,
            "platform_digests": inspected.platform_digests,
            "python_version": inspected.python_version,
        }
        content = _version_fields(RuntimeProfileVersion, RUNTIME_FIELDS, image)
        if profile is None:
            profile = RuntimeProfile.create_with_version(
                name=RUNTIME_PROFILE, actor=actor, change_reason="確認用（seed_dev）", **content
            )
            state = "作成"
        else:
            # 資源の上限は、管理画面で変えた値を残す
            current = profile.current_version
            if current is not None:
                content |= {k: getattr(current, k) for k in RUNTIME_FIELDS if k not in image}
            before = profile.current_version_id
            number = current.number if current else 0
            profile.revise(actor=actor, expected_version=number, change_reason="確認用（seed_dev）", **content)
            state = "そのまま" if profile.current_version_id == before else "新しい版"
        if not profile.is_active:
            profile.is_active = True
            profile.save(update_fields=["is_active", "updated"])
        if not RuntimeProfile.objects.filter(deleted=False, is_default=True).exists():
            profile.make_default()
            state += "。既定にしました"
        self._log("Runtime Profile", f"{RUNTIME_PROFILE}（{inspected.reference.digest[:19]}…。{state}）")

    def _check_schema(self) -> None:
        """Yorikiと同じPostgreSQLに、確認用のスキーマと、2つの表だけを読むロールを作る（表は毎回作り直す）"""
        schema, role = sql.Identifier(SCHEMA), sql.Identifier(self.db_role)
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(schema))
            cursor.execute(sql.SQL("DROP TABLE IF EXISTS {}.vendors, {}.invoices").format(schema, schema))
            cursor.execute(
                sql.SQL(
                    "CREATE TABLE {}.vendors (code text PRIMARY KEY, name text NOT NULL, invoice_number text NOT NULL)"
                ).format(schema)
            )
            cursor.execute(
                sql.SQL(
                    "CREATE TABLE {}.invoices (id integer PRIMARY KEY, vendor_code text NOT NULL, "
                    "month text NOT NULL, amount integer NOT NULL)"
                ).format(schema)
            )
            cursor.executemany(f"INSERT INTO {SCHEMA}.vendors VALUES (%s, %s, %s)", VENDORS)
            cursor.executemany(f"INSERT INTO {SCHEMA}.invoices VALUES (%s, %s, %s, %s)", INVOICES)
            cursor.execute(
                "SELECT shobj_description(oid, 'pg_authid') FROM pg_roles WHERE rolname = %s", [self.db_role]
            )
            row = cursor.fetchone()
            if row is not None and row[0] != MARK:
                raise SeedError(f"ロール {self.db_role} は seed_dev が作ったものではありません")
            verb = "CREATE" if row is None else "ALTER"
            cursor.execute(sql.SQL(verb + " ROLE {} LOGIN PASSWORD {}").format(role, sql.Literal(DB_ROLE_PASSWORD)))
            cursor.execute(sql.SQL("COMMENT ON ROLE {} IS {}").format(role, sql.Literal(MARK)))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, role))
            cursor.execute(sql.SQL("GRANT SELECT ON {}.vendors, {}.invoices TO {}").format(schema, schema, role))
        self._log(
            "確認用のスキーマ",
            f"{SCHEMA}（取引先 {len(VENDORS):,}件、請求 {len(INVOICES):,}件。ロール {self.db_role}）",
        )

    def _connector(self, actor: User) -> None:
        settings_dict = connection.settings_dict
        values = {
            "extension": builtin.POSTGRESQL,
            "host": settings_dict["HOST"] or "localhost",
            "port": int(settings_dict["PORT"] or 5432),
            "database": settings_dict["NAME"],
            "username": self.db_role,
            "password": DB_ROLE_PASSWORD,
            "tls": TLSMode.DISABLE,
            "is_active": True,
        }
        connector = _own(Connector, CONNECTOR, actor)
        conn = connector.connection if connector else _own(DatabaseConnection, DB_CONNECTION, actor)
        if conn is not None and conn.created_by_id != actor.pk:
            raise SeedError(f"Connectorの接続先「{conn.name}」は seed_dev が作ったものではありません")
        if conn is None:
            conn = DatabaseConnection.objects.create(name=DB_CONNECTION, created_by=actor, **values)
        else:
            for key, value in values.items():
                setattr(conn, key, value)
            conn.save()
        content = {
            "description": "確認用の取引先と請求の記録（seed_dev が作るスキーマ）",
            "default_schema": SCHEMA,
            "tables": TABLES,
            "max_rows": 1000,
            "max_result_bytes": 10 * 1024 * 1024,
            "timeout_seconds": 30,
            "is_sensitive": False,
        }
        assert set(content) == set(CONNECTOR_FIELDS)
        if connector is None:
            connector = Connector.create_with_version(
                actor=actor,
                change_reason="確認用（seed_dev）",
                content=content,
                name=CONNECTOR,
                connection=conn,
                scope=ConnectorScope.COMPANY,
            )
            state = "作成"
        else:
            before = connector.current_version_id
            number = connector.current_version.number if connector.current_version else 0
            connector.revise(actor=actor, expected_version=number, change_reason="確認用（seed_dev）", **content)
            state = "そのまま" if connector.current_version_id == before else "新しい版"
            if not connector.is_active:
                connector.is_active = True
                connector.save(update_fields=["is_active", "updated"])
        self._log("Connector", f"{CONNECTOR}（全社。{state}）")

    def _task(self, owner: User, model_profile: ModelProfile) -> TaskDefinition:
        """確認用の社員の個人のタスク。個人のタスクは持ち主だけのものなので、持ち主と名前で探す。
        失敗は本人の画面の通知へ知らせる（スケジュールの入口に要る。design.md §4.2）"""
        values = TASK_CONTENT | {
            "model_profile": model_profile,
            "destination": Destination.personal_in_app(),
            "notify_events": [NotifyEvent.FAILED],
        }
        content = _version_fields(TaskDefinitionRevision, TASK_FIELDS, values)
        task = TaskDefinition.objects.filter(scope=TaskScope.PERSONAL, owner=owner, name=TASK, deleted=False).first()
        if task is None:
            task = TaskDefinition.create_with_revision(
                scope=TaskScope.PERSONAL, name=TASK, actor=owner, change_reason="確認用（seed_dev）", content=content
            )
            self._log("タスク", f"{TASK}（{owner.username} の個人のタスク。作成）")
            return task
        before = task.current_revision_id
        task.revise(actor=owner, expected_version=task.version_number, change_reason="確認用（seed_dev）", **content)
        state = "そのまま" if task.current_revision_id == before else "新しい版"
        if task.suspended:
            task.set_suspended(False, actor=owner)
            state += "。再開しました"
        self._log("タスク", f"{TASK}（{owner.username} の個人のタスク。{state}）")
        return task

    def _schedule(self, task: TaskDefinition, owner: User) -> None:
        """確認用のタスクのスケジュールの入口。停止・版を変えたときは元に戻す"""
        content = _version_fields(TriggerBindingRevision, TRIGGER_REVISION_FIELDS, SCHEDULE_CONTENT)
        binding = TriggerBinding.objects.alive().filter(task=task, name=SCHEDULE, extension=SCHEDULE_TRIGGER).first()
        if binding is None:
            TriggerBinding.create_with_revision(
                task=task,
                name=SCHEDULE,
                actor=owner,
                change_reason="確認用（seed_dev）",
                content=content,
                extension=SCHEDULE_TRIGGER,
            )
            self._log("スケジュールの入口", f"{SCHEDULE}（作成）")
            return
        before = binding.current_revision_id
        binding.revise(
            actor=owner, expected_version=binding.version_number, change_reason="確認用（seed_dev）", **content
        )
        state = "そのまま" if binding.current_revision_id == before else "新しい版"
        if binding.suspended:
            # 停止の間の予定は飛ばし、次の予定時刻を今から計算し直す（停止を解く画面と同じ）
            binding.suspended, binding.next_fire_at = False, binding.schedule_next()
            binding.save(update_fields=["suspended", "next_fire_at", "updated"])
            state += "。再開しました"
        self._log("スケジュールの入口", f"{SCHEDULE}（{state}）")

    def _oauth_app(self, service: OAuthService, actor: User, member: User) -> None:
        """偽の連携先。確認用の社員の接続は切り、個人Connectorの名前と説明を戻す（E2Eは未接続から始める）"""
        client_id, account = OAUTH_APPS[service]
        app = OAuthApp.objects.filter(service=service, deleted=False).first()
        if app is not None and (app.created_by_id != actor.pk or app.client_id != client_id):
            raise SeedError(f"個人Connectorの連携先（{service.label}）は seed_dev が作ったものではありません")
        values = {
            "client_secret": OAUTH_CLIENT_SECRET,
            **account,
            "allowed_email_domains": [OAUTH_DOMAIN],
            "is_active": True,
        }
        if app is None:
            OAuthApp.objects.create(service=service, client_id=client_id, created_by=actor, **values)
            state = "作成"
        else:
            for key, value in values.items():
                setattr(app, key, value)
            app.save()
            state = "そのまま"
        disconnected, _ = UserOAuthToken.objects.filter(user=member, service=service).delete()
        connector = Connector.objects.filter(
            scope=ConnectorScope.PERSONAL, owner=member, service=service, deleted=False
        ).first()
        if connector is not None:
            connector.revise(
                actor=member,
                expected_version=connector.version_number,
                **personal_version(description=DEFAULT_DESCRIPTIONS[service]),
            )
            if connector.name != DEFAULT_NAMES[service]:
                connector.name = DEFAULT_NAMES[service]
                connector.save(update_fields=["name", "updated"])
        if disconnected:
            state += f"。{member.username} の接続を切りました"
        self._log("個人Connectorの連携先", f"偽の{service.label}（{state}）")

    def _skill(self, department: Department, actor: User) -> None:
        """確認用の部門のSkill。公開中の版の中身・資料が違えば（停止していれば）、新しい版を公開して元に戻す。
        編集中のDraftは消す"""
        content = SKILL_CONTENT
        assert set(content) == set(SKILL_FIELDS)
        skill = Skill.objects.filter(
            scope=SkillScope.DEPARTMENT, department=department, name=SKILL, deleted=False
        ).first()
        if skill is not None and skill.created_by_id != actor.pk:
            raise SeedError(f"「{SKILL}」（Skill）は seed_dev が作ったものではありません")
        state = "作成" if skill is None else "そのまま"
        if skill is None or not self._skill_matches(skill, content):
            with transaction.atomic():
                if skill is None:
                    skill = Skill.create_with_draft(
                        scope=SkillScope.DEPARTMENT, name=SKILL, actor=actor, department=department, **content
                    )
                    draft = skill.drafts.get()
                else:
                    SkillDraft.objects.filter(skill=skill).delete()
                    draft = SkillDraft.open(skill, actor=actor)
                    draft.assets.all().delete()
                    draft.revise(actor=actor, expected_revision=draft.revision, **content)
                    state = "新しい版"
                draft.add_asset(
                    key=SKILL_ASSET_KEY,
                    role=SkillAssetRole.REFERENCE,
                    description="取引先の確認の手順",
                    src=io.BytesIO(SKILL_ASSET),
                    filename=SKILL_ASSET_NAME,
                    actor=actor,
                    expected_revision=draft.revision,
                )
                skill.publish_draft(
                    draft.uid, actor=actor, expected_revision=draft.revision, change_reason="確認用（seed_dev）"
                )
        if skill.suspended:
            skill.set_suspended(False, actor=actor)
            state += "。再開しました"
        self._log("Skill", f"{SKILL}（{DEPARTMENT}。{state}）")

    @staticmethod
    def _skill_matches(skill: Skill, content: dict[str, Any]) -> bool:
        """公開中の版が、中身・資料とも確認用のものと同じか。編集中のDraftがあれば違うものとして扱う"""
        version = skill.current_version
        if version is None or skill.drafts.exists() or version.content() != content:
            return False
        assets = list(version.assets.select_related("resource_version__blob"))
        return [(a.key, a.resource_version.read()) for a in assets] == [(SKILL_ASSET_KEY, SKILL_ASSET)]


def _own[M: models.Model](model: type[M], name: str, actor: User) -> M | None:
    """seed_dev が作った（作成者が確認用の全社の担当の）削除されていないもの。同じ名前でほかのものがあれば止める"""
    found = model._default_manager.filter(name=name, deleted=False).first()
    if found is not None and found.created_by_id != actor.pk:  # type: ignore[attr-defined]
        raise SeedError(f"「{name}」（{model._meta.verbose_name}）は seed_dev が作ったものではありません")
    return found


def _permission(perm: AppPermission | str) -> Permission:
    app_label, codename = to_perm_str(perm).split(".", 1)
    return Permission.objects.get(content_type__app_label=app_label, codename=codename)


def _version_fields(model: type[models.Model], names: Iterable[str], values: dict[str, Any]) -> dict[str, Any]:
    """版の項目をすべてそろえる（指定のないものはModelの既定値）。revise() は全項目で前の版と比べる"""
    result = {}
    for name in names:
        if name in values:
            result[name] = values[name]
            continue
        model_field = model._meta.get_field(name)
        assert isinstance(model_field, models.Field)
        result[name] = model_field.get_default()
    return result
