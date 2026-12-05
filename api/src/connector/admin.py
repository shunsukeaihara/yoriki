from django.contrib import admin

from utils.admin import ReadOnlyAdmin

from .models import Connector, ConnectorVersion, DatabaseConnection, OAuthApp, UserOAuthToken


@admin.register(DatabaseConnection)
class DatabaseConnectionAdmin(ReadOnlyAdmin):
    """パスワードは EncryptedSecretField（editable=False）なので管理画面のフォームに出ない。作成と変更は
    DatabaseConnectionSerializer で行う（接続先を変えるときにパスワードを入れ直させる検証がある）
    """

    readonly_fields = ("uid", "created_by", "created", "updated")
    list_display = ("id", "uid", "name", "extension", "host", "port", "database", "is_active", "deleted", "updated")
    list_filter = ("extension", "is_active", "deleted")
    search_fields = ("uid", "name", "host")


@admin.register(Connector)
class ConnectorAdmin(ReadOnlyAdmin):
    """作成と版の追加は ConnectorSerializer で行う（ここで作ると、版のないConnectorができてしまう）"""

    readonly_fields = ("uid", "connection", "owner", "current_version", "created_by", "created", "updated")
    list_display = ("id", "uid", "name", "scope", "connection", "owner", "current_version", "is_active", "deleted")
    list_filter = ("scope", "is_active", "deleted")
    search_fields = ("uid", "name", "connection__name", "connection__host")


@admin.register(ConnectorVersion)
class ConnectorVersionAdmin(ReadOnlyAdmin):
    """版は Connector.revise() でだけ作る"""

    readonly_fields = ("uid", "connector", "created_by", "created")
    list_display = ("id", "connector", "number", "is_sensitive", "created")


@admin.register(OAuthApp)
class OAuthAppAdmin(ReadOnlyAdmin):
    """client secretは EncryptedSecretField（editable=False）なので出ない。作成と変更は OAuthAppSerializer で行う"""

    readonly_fields = ("uid", "created_by", "created", "updated")
    list_display = ("id", "uid", "service", "client_id", "is_active", "deleted", "updated")
    list_filter = ("service", "is_active", "deleted")


@admin.register(UserOAuthToken)
class UserOAuthTokenAdmin(ReadOnlyAdmin):
    """tokenは EncryptedSecretField（editable=False）なので出ない。接続と切断は本人が業務画面で行う"""

    readonly_fields = ("user", "app", "created", "updated")
    list_display = ("id", "user", "service", "account_email", "status", "expires", "updated")
    list_filter = ("service", "status")
    search_fields = ("user__email", "account_email")
