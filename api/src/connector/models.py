"""外部データへの接続（Connector。design.md §4.9）。

基盤管理者が登録する。接続先と資格情報は接続（社内DBでは DatabaseConnection）に持ち、Connectorは1つの接続の上で
エージェントが扱える範囲を決める。1つの接続の上に、範囲と使える人の違うConnectorを複数作れる（design.md §4.9.1）。
資格情報は `EncryptedSecretField` で暗号化して保存し、平文はAdapterの中でだけ復号する（Runner・Sandbox・ログ・画面へ
出さない）。

エージェントが扱える範囲（境界。公開する表・ビュー、上限、機密のフラグ）は不変の版（ConnectorVersion）で持つ。
境界の変更は、実行中のRunにも次の操作から効く（管理者の責任）。操作のたびに使った版をToolInvocationに記録する
（authorization.md §7.2）。

Connectorは範囲（個人・部門・全社・システム）を持つ（authorization.md §5.2）。範囲と部門は作成時に決めて変えない。
会話で使えるのは、部門のものは使える部門の人、全社のものは全員で、システムのものは会話では使わない
（`ConnectorQuerySet.usable_by()`、`Connector.can()`）。作成・編集・削除と管理画面での参照は、所属を問わず
Django標準のpermission（`connector.add_connector` 等）だけで判定する（基盤の管理）。
接続は版を持たず、変えると次の操作から効く。

個人のConnector（design.md §4.9.7）は、接続の代わりに持ち主の本人のOAuthのtoken（UserOAuthToken）で動く。
OAuthのアプリは連携先（OAuthApp）として管理画面で種類ごとに1つ登録し、本人が業務画面で接続したときに作る。
"""

from enum import Enum
from typing import Any

from auditlog.registry import auditlog
from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.db import models, transaction
from django.utils.translation import gettext_lazy as _

from plugin import builtin, registry
from plugin.spec import ExtensionType
from user.models import Department, usable_department_ids
from utils.fields import EncryptedSecretField, NanoidField

from .errors import VersionConflict


class TLSMode(models.IntegerChoices):
    """接続先との通信の暗号化"""

    DISABLE = 1, _("暗号化しない")
    REQUIRE = 2, _("暗号化する（証明書を確かめない）")
    VERIFY = 3, _("暗号化して証明書を確かめる")


class Operation(models.TextChoices):
    """Connectorの操作。値はToolの名前（harness.md §10.2）"""

    DATASOURCE_DESCRIBE = "datasource_describe", _("表・列の説明を見る")
    DATASOURCE_QUERY = "datasource_query", _("SELECT文で読み取る")
    FILES_SEARCH = "files_search", _("ファイルを検索する")
    FILES_LIST = "files_list", _("フォルダの中を一覧する")
    FILES_DOWNLOAD = "files_download", _("ファイルを取得する")


# 社内DBのConnectorの操作は、どれも読取り（design.md §4.9.1）
DATASOURCE_OPERATIONS = (Operation.DATASOURCE_DESCRIBE, Operation.DATASOURCE_QUERY)
# 個人のConnector（本人のファイル）の操作も、どれも読取り（design.md §4.9.7）
FILES_OPERATIONS = (Operation.FILES_SEARCH, Operation.FILES_LIST, Operation.FILES_DOWNLOAD)


class DatabaseConnection(models.Model):
    """社内DBへの接続先と資格情報。permissionを持つ人（既定では基盤管理者）だけが登録・変更する。エージェントには見せない。

    種別（Adapter）は作成した後は変えない（SQLの方言と既定のスキーマの意味が変わるため）。接続先（ホスト・ポート・DB名）は
    変えられるが、そのときはパスワードを入れ直す（登録済みのパスワードを別のサーバーへ送らないため。
    DatabaseConnectionUpdateSerializer）。版は持たず、変えると実行中のRunにも次の操作から効く
    """

    uid = NanoidField(unique=True)
    name = models.CharField(_("名前"), max_length=100)
    # 使うAdapter（Pluginのextension_id。例：yoriki.connector.postgresql。design.md §3.11.1）
    extension = models.CharField(_("種別"), max_length=200)
    host = models.CharField(_("ホスト"), max_length=255)
    port = models.PositiveIntegerField(_("ポート"))
    database = models.CharField(_("DB名"), max_length=128)
    username = models.CharField(_("ユーザー名"), max_length=128)
    password = EncryptedSecretField(_("パスワード"))
    tls = models.PositiveSmallIntegerField(_("通信の暗号化"), choices=TLSMode.choices, default=TLSMode.VERIFY)
    connect_timeout_seconds = models.PositiveIntegerField(_("接続のタイムアウト（秒）"), default=10)
    # 全Workerを通した同時実行数の上限。この接続の上のConnectorを合わせて数える（ConnectionLease。design.md §4.9.5）
    max_concurrency = models.PositiveIntegerField(_("同時実行数の上限"), default=4)
    is_active = models.BooleanField(_("有効"), default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name=_("作成者")
    )

    created = models.DateTimeField(auto_now_add=True, db_index=True)
    updated = models.DateTimeField(auto_now=True)
    deleted = models.BooleanField(default=False)

    class Meta:
        verbose_name = _("接続先")
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["name"], condition=models.Q(deleted=False), name="uniq_database_connection_name"
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def extension_name(self) -> str:
        return registry.display_name(self.extension)

    @property
    def uses_schemas(self) -> bool:
        """表の名前にスキーマがある種別か（MySQLはDB名がスキーマなので持たない）"""
        return registry.has_capability(self.extension, builtin.SCHEMAS)

    @property
    def kind_default_schema(self) -> str:
        """表の名前にスキーマを書かなかったときの、種別の既定のスキーマ"""
        return registry.config_default(self.extension, "default_schema", "") or ""


class OAuthService(models.TextChoices):
    """個人のConnectorのサービス（design.md §4.9.7）。値は連携先の種類と、URLの一部（外部仕様の文字列）"""

    GOOGLE = "google", _("Google Drive")
    MICROSOFT = "microsoft", _("Microsoft（OneDrive・SharePoint）")


class OAuthAppQuerySet(models.QuerySet):
    def active(self) -> "OAuthAppQuerySet":
        return self.filter(deleted=False, is_active=True)


class OAuthApp(models.Model):
    """個人のConnectorの連携先（OAuthのアプリ）。permissionを持つ人（既定では基盤管理者）が管理画面で種類ごとに1つ
    登録する（design.md §4.9.7）。SSOの設定（user.SSOProvider）とは別に持ち、SSOと同じアプリを入れてもよい。

    種類は作成した後は変えない。接続できるのは自社のアカウントだけ（Microsoftはテナント、GoogleはWorkspaceの
    ドメインを固定し、メールアドレスのドメインも確かめる。connector/oauth.py）。無効にした連携先の個人のConnectorは
    使えない
    """

    uid = NanoidField(unique=True)
    service = models.CharField(_("種類"), max_length=20, choices=OAuthService.choices)
    client_id = models.CharField(_("client ID"), max_length=500)
    client_secret = EncryptedSecretField(_("client secret"))
    # Microsoft: 自社のテナントを固定し、他のテナントのアカウントを受け付けない
    tenant_id = models.CharField(_("テナントID"), max_length=200, blank=True)
    # Google: IDトークンの hd がこのドメインと一致するアカウントだけを受け付ける（私物のGoogleアカウントを除く）
    hosted_domain = models.CharField(_("Workspaceのドメイン"), max_length=253, blank=True)
    allowed_email_domains = ArrayField(
        models.CharField(max_length=253), verbose_name=_("許可するメールアドレスのドメイン"), default=list
    )
    is_active = models.BooleanField(_("有効"), default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name=_("作成者")
    )

    created = models.DateTimeField(auto_now_add=True, db_index=True)
    updated = models.DateTimeField(auto_now=True)
    deleted = models.BooleanField(default=False)

    objects = OAuthAppQuerySet.as_manager()

    class Meta:
        verbose_name = _("個人Connectorの連携先")
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(
                fields=["service"], condition=models.Q(deleted=False), name="uniq_oauth_app_service"
            ),
        ]

    def __str__(self):
        return self.get_service_display()

    def in_service(self) -> bool:
        return self.is_active and not self.deleted

    def allows_email(self, email: str) -> bool:
        domain = email.lower().rpartition("@")[2]
        return bool(domain) and domain in self.allowed_email_domains


class OAuthTokenStatus(models.IntegerChoices):
    ACTIVE = 1, _("使える")
    # refresh tokenが失効した（取り消された、期限が切れた等）。本人が接続し直すまで使えない
    REAUTH_REQUIRED = 2, _("再接続が必要")


class UserOAuthToken(models.Model):
    """本人が接続したときに得たOAuthのtoken（design.md §4.9.7）。本人とサービスごとに1つ。

    tokenは暗号化して保存し、Connectorの処理の中でだけ復号する（Runner・Sandbox・ログ・画面へ出さない）。
    更新（refresh）は行ロックを取ってから1つのプロセスだけが行う（refresh tokenは使うたびに替わりうるため。
    connector/oauth.py の access_token()）。切断すると行ごと消す
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="oauth_tokens", verbose_name=_("ユーザー")
    )
    service = models.CharField(_("種類"), max_length=20, choices=OAuthService.choices)
    # 接続したときの連携先。連携先を消して作り直したら、接続し直すまで使えない
    app = models.ForeignKey(OAuthApp, on_delete=models.PROTECT, related_name="tokens", verbose_name=_("連携先"))
    # 接続したアカウント（自社のアカウント。本人のYorikiのメールアドレスと同じとは限らない）
    account_email = models.EmailField(_("接続したアカウント"))
    scopes = ArrayField(models.CharField(max_length=500), verbose_name=_("許可されたscope"), default=list)
    access_token = EncryptedSecretField(_("access token"))
    refresh_token = EncryptedSecretField(_("refresh token"))
    expires = models.DateTimeField(_("access tokenの期限"), null=True, blank=True)
    status = models.PositiveSmallIntegerField(
        _("状態"), choices=OAuthTokenStatus.choices, default=OAuthTokenStatus.ACTIVE
    )

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("個人Connectorのtoken")
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(fields=["user", "service"], name="uniq_user_oauth_token_service"),
        ]

    def __str__(self):
        return f"{self.user_id}:{self.service}"

    def is_usable(self) -> bool:
        """使える状態で、接続したときの連携先が今も有効か"""
        return self.status == OAuthTokenStatus.ACTIVE and self.app.in_service()


class ConnectorScope(models.IntegerChoices):
    """Connectorの範囲（authorization.md §2）。値はSkillの範囲（skill.models.SkillScope）とそろえる"""

    PERSONAL = 1, _("個人")
    DEPARTMENT = 2, _("部門")
    COMPANY = 3, _("全社")
    SYSTEM = 4, _("システム")


class ConnectorAction(Enum):
    """Connectorに対する操作。管理画面の操作はpermissionだけで判定するので、ここには持たない"""

    USE = "use"  # 会話で使う


class ConnectorQuerySet(models.QuerySet):
    def in_service(self) -> "ConnectorQuerySet":
        """Connectorと接続が有効で、版があり、接続のPluginが使えるもの（停止したPluginは、接続を停止したのと同じ）。
        個人のものは、持ち主が有効で、本人のtokenが使える状態で、接続したときの連携先が有効なもの"""
        shared = models.Q(
            connection__deleted=False,
            connection__is_active=True,
            connection__extension__in=registry.available_ids(ExtensionType.CONNECTOR),
        )
        token = UserOAuthToken.objects.filter(
            user=models.OuterRef("owner"),
            service=models.OuterRef("service"),
            status=OAuthTokenStatus.ACTIVE,
            app__deleted=False,
            app__is_active=True,
        )
        personal = models.Q(scope=ConnectorScope.PERSONAL, owner__is_active=True) & models.Q(models.Exists(token))
        return self.filter(shared | personal, deleted=False, is_active=True, current_version__isnull=False)

    def usable_by(self, user, *, personal: bool = False) -> "ConnectorQuerySet":
        """会話で使えるConnector（`ConnectorAction.USE`）。部門のものは使える部門の人、全社のものは全員。
        `personal` なら本人の個人のものも含める。個人のものは今は本人の会話でだけ使い、タスク・Skillでは使わない
        （design.md §4.9.7。個人のタスクとSkillの宣言は後の段階で決める）"""
        if not user.is_active:
            return self.none()
        condition = models.Q(scope=ConnectorScope.DEPARTMENT, department__in=Department.objects.usable_by(user)) | (
            models.Q(scope=ConnectorScope.COMPANY)
        )
        if personal:
            condition |= models.Q(scope=ConnectorScope.PERSONAL, owner=user)
        return self.in_service().filter(condition)


class Connector(models.Model):
    """1つの接続の上で、エージェントが扱える範囲（境界）を決める。

    使う接続は作成した後は変えない（公開した表・ビューは、その接続のDBのものなので）。部門・全社・システムのものは
    社内DBの接続の上に作る。個人のものは接続を持たず、持ち主の本人のtoken（持ち主とサービスで決まる
    UserOAuthToken）で動き、本人が見られるもの全部を扱う（design.md §4.9.7）
    """

    uid = NanoidField(unique=True)
    name = models.CharField(_("名前"), max_length=100)
    connection = models.ForeignKey(
        DatabaseConnection,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="connectors",
        verbose_name=_("接続先"),
    )
    # 個人の範囲の持ち主とサービス（本人とサービスごとに1つ）。部門・全社・システムでは持たない
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="personal_connectors",
        verbose_name=_("持ち主"),
    )
    service = models.CharField(_("サービス"), max_length=20, choices=OAuthService.choices, blank=True)
    current_version = models.ForeignKey(
        "ConnectorVersion",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("現在の版"),
    )
    scope = models.PositiveSmallIntegerField(_("範囲"), choices=ConnectorScope.choices)
    # 部門の範囲の部門。範囲と部門は作成時に決めて変えない（別の部門へ移すのは組織の再編の操作。authorization.md §9）
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, null=True, blank=True, related_name="+", verbose_name=_("部門")
    )
    is_active = models.BooleanField(_("有効"), default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name=_("作成者")
    )

    created = models.DateTimeField(auto_now_add=True, db_index=True)
    updated = models.DateTimeField(auto_now=True)
    deleted = models.BooleanField(default=False)

    objects = ConnectorQuerySet.as_manager()

    class Meta:
        verbose_name = _("Connector")
        verbose_name_plural = verbose_name
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(scope=ConnectorScope.DEPARTMENT, department__isnull=False)
                    | models.Q(
                        scope__in=[ConnectorScope.PERSONAL, ConnectorScope.COMPANY, ConnectorScope.SYSTEM],
                        department__isnull=True,
                    )
                ),
                name="connector_scope_department",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(scope=ConnectorScope.PERSONAL, owner__isnull=False, connection__isnull=True)
                    & ~models.Q(service="")
                    | ~models.Q(scope=ConnectorScope.PERSONAL)
                    & models.Q(owner__isnull=True, connection__isnull=False, service="")
                ),
                name="connector_scope_owner",
            ),
            # 名前は、部門・全社・システムのもので重ねず、個人のものは持ち主ごとに重ねない
            models.UniqueConstraint(
                fields=["name"],
                condition=models.Q(deleted=False) & ~models.Q(scope=ConnectorScope.PERSONAL),
                name="uniq_connector_name",
            ),
            models.UniqueConstraint(
                fields=["owner", "name"],
                condition=models.Q(deleted=False, scope=ConnectorScope.PERSONAL),
                name="uniq_personal_connector_name",
            ),
            models.UniqueConstraint(
                fields=["owner", "service"],
                condition=models.Q(deleted=False, scope=ConnectorScope.PERSONAL),
                name="uniq_personal_connector_service",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def extension(self) -> str:
        return self.connection.extension if self.connection else ""

    @property
    def extension_name(self) -> str:
        """種類の表示名。社内DBは接続のAdapterの名前、個人のものはサービスの名前"""
        return self.connection.extension_name if self.connection else self.get_service_display()

    @property
    def is_personal(self) -> bool:
        return self.scope == ConnectorScope.PERSONAL

    def personal_token(self) -> "UserOAuthToken | None":
        """個人のConnectorの、持ち主の本人のtoken（接続していなければNone）"""
        if self.owner is None:
            return None
        return UserOAuthToken.objects.select_related("app").filter(user=self.owner, service=self.service).first()

    @property
    def database_connection(self) -> DatabaseConnection:
        """社内DBの接続（部門・全社・システムのもの）。個人のものは接続を持たないので使わない"""
        assert self.connection is not None, "個人のConnectorは接続を持たない"
        return self.connection

    @property
    def version_number(self) -> int:
        return self.current_version.number if self.current_version else 0

    @property
    def operations(self) -> tuple[Operation, ...]:
        """このConnectorが提供する操作"""
        return FILES_OPERATIONS if self.is_personal else DATASOURCE_OPERATIONS

    def in_service(self) -> bool:
        """`ConnectorQuerySet.in_service()` と同じ規則"""
        if self.deleted or not self.is_active or self.current_version_id is None:
            return False
        if self.is_personal:
            token = self.personal_token()
            return self.owner is not None and self.owner.is_active and token is not None and token.is_usable()
        assert self.connection is not None  # 部門・全社・システムのものは接続を持つ（connector_scope_owner）
        return (
            not self.connection.deleted
            and self.connection.is_active
            and registry.is_available(self.connection.extension)
        )

    def can(self, user, action: ConnectorAction, *, personal: bool = False) -> bool:
        """利用者がこの操作をできるか。一覧の `ConnectorQuerySet.usable_by()` と同じ規則。
        個人のものは `personal` のときだけ、本人に許す"""
        if not user.is_active or not self.in_service():
            return False
        if self.is_personal:
            return personal and self.owner_id == user.pk
        if self.scope == ConnectorScope.DEPARTMENT:
            return self.department_id in usable_department_ids(user)
        return self.scope == ConnectorScope.COMPANY

    def operations_for(self, user) -> set[Operation]:
        """利用者がこのConnectorで使える操作。使えるならすべての操作"""
        return set(self.operations) if self.can(user, ConnectorAction.USE) else set()

    @classmethod
    @transaction.atomic
    def create_with_version(
        cls, *, actor, change_reason: str = "", content: dict[str, Any], **fields: Any
    ) -> "Connector":
        """Connectorと最初の版を作る"""
        connector = cls.objects.create(created_by=actor, **fields)
        connector.revise(actor=actor, expected_version=0, change_reason=change_reason, **content)
        return connector

    @transaction.atomic
    def revise(self, *, actor, expected_version: int, change_reason: str = "", **fields: Any) -> "ConnectorVersion":
        """境界（公開する表、上限、機密のフラグ）を変えた新しい版を作り、現在の版にする。

        編集を始めた後に他の人が版を作っていた・削除されていたら VersionConflict。中身が現在の版と同じなら版を作らず、
        現在の版を返す。Connectorの行のロックは呼び出し元のtransactionの終わりまで続く
        """
        current = Connector.objects.select_for_update(of=("self",)).select_related("current_version").get(pk=self.pk)
        if current.deleted:
            # 編集を始めた後に削除された
            raise VersionConflict("deleted")
        latest = current.current_version
        latest_number = latest.number if latest else 0
        if latest_number != expected_version:
            raise VersionConflict(f"expected={expected_version} latest={latest_number}")
        if latest and all(getattr(latest, name) == fields[name] for name in VERSION_FIELDS):
            self.current_version = latest
            return latest
        version = ConnectorVersion.objects.create(
            connector=current, number=latest_number + 1, created_by=actor, change_reason=change_reason, **fields
        )
        current.current_version = version
        current.save(update_fields=["current_version", "updated"])
        self.current_version = version
        return version


# 版に入れる項目（境界）。変えると新しい版になる
VERSION_FIELDS = (
    "description",
    "default_schema",
    "tables",
    "max_rows",
    "max_result_bytes",
    "timeout_seconds",
    "is_sensitive",
)


class ConnectorVersion(models.Model):
    """Connectorの境界の版。作成後に変更・削除しない（切り戻しも新しい版を作る）。

    `tables` は公開する表・ビューの一覧で、`[{"schema": "public", "name": "vendors", "description": "取引先",
    "columns": {"code": "取引先コード"}}]` の形にする（列の説明は任意）。エージェントはここにある表・ビューだけを
    問い合わせられる。個人情報を含む列は、その列を除いたビューを作って公開する（design.md §4.9.2）
    """

    uid = NanoidField(unique=True)
    connector = models.ForeignKey(
        Connector, on_delete=models.PROTECT, related_name="versions", verbose_name=_("Connector")
    )
    number = models.PositiveIntegerField(_("版"))
    description = models.TextField(_("説明"), blank=True)
    # 表の名前にスキーマを書かなかったときのスキーマ。実行するSQLでは、表の名前にこのスキーマを付ける
    default_schema = models.CharField(_("既定のスキーマ"), max_length=128, blank=True)
    tables = models.JSONField(_("公開する表・ビュー"), default=list)
    max_rows = models.PositiveIntegerField(_("行数の上限"), default=1000)
    max_result_bytes = models.PositiveIntegerField(_("結果のサイズの上限（バイト）"), default=10 * 1024 * 1024)
    timeout_seconds = models.PositiveIntegerField(_("実行時間の上限（秒）"), default=30)
    # 個人情報を主な中身とする接続先。ローカルLLMのモデルを使うタスク・会話にだけ割り当てる（design.md §4.9.1）
    is_sensitive = models.BooleanField(_("機密"), default=False)
    change_reason = models.CharField(_("変更理由"), max_length=500, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", verbose_name=_("作成者")
    )

    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Connectorの版")
        verbose_name_plural = verbose_name
        constraints = [
            models.UniqueConstraint(fields=["connector", "number"], name="uniq_connector_version_number"),
        ]

    def __str__(self):
        return f"{self.connector} v{self.number}"


class ConnectionLease(models.Model):
    """接続の同時実行の枠（design.md §4.9.5）。エージェントの操作の間だけ持ち、終われば消す。

    枠を取るときは接続の行をロックして数えるので、全Workerを通して上限を超えない（connector/limits.py）。
    Workerが落ちて消せなかった枠は、期限を過ぎたら数えない
    """

    connection = models.ForeignKey(
        DatabaseConnection, on_delete=models.CASCADE, related_name="leases", verbose_name=_("接続先")
    )
    # 枠を持つもの（ToolInvocationのuid）。調べるときに使う
    holder = models.CharField(_("保持者"), max_length=100)
    expires = models.DateTimeField(_("期限"))

    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("接続の同時実行の枠")
        verbose_name_plural = verbose_name
        indexes = [models.Index(fields=["connection", "expires"])]

    def __str__(self):
        return f"{self.connection_id}:{self.holder}"


# パスワード・secret・tokenは暗号化した値でも監査ログに残さない。tokenの更新（期限とaccess token）は記録しない
auditlog.register(DatabaseConnection, exclude_fields=["password", "updated"])
auditlog.register(OAuthApp, exclude_fields=["client_secret", "updated"])
auditlog.register(UserOAuthToken, exclude_fields=["access_token", "refresh_token", "expires", "updated"])
auditlog.register(Connector, exclude_fields=["updated"])
auditlog.register(ConnectorVersion)
