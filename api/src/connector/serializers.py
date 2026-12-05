from collections import defaultdict
from typing import Any

from django.db import transaction
from django.utils.translation import gettext_lazy as _
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from plugin import registry
from plugin.fields import ExtensionField
from plugin.spec import ExtensionType
from user.models import Department
from user.serializers import DOMAIN_RE, MinimumDepartmentSerializer
from utils.crypto import is_encryption_configured
from utils.exceptions import Conflict

from .adapters.base import Param, QueryResult, TableInfo, to_text
from .errors import VersionConflict
from .models import (
    VERSION_FIELDS,
    Connector,
    ConnectorScope,
    ConnectorVersion,
    DatabaseConnection,
    OAuthApp,
    OAuthService,
    OAuthTokenStatus,
    Operation,
)
from .oauth import callback_url

MAX_TABLES = 500
# 管理画面で作るConnectorの範囲（部門・全社・システム）
SHARED_SCOPE_CHOICES = [(value, label) for value, label in ConnectorScope.choices if value != ConnectorScope.PERSONAL]
MAX_PARAMS = 100


class ConnectorTableEntrySerializer(serializers.Serializer):
    """公開する表・ビュー（版の `tables` の1件）"""

    schema = serializers.CharField(
        max_length=128, required=False, allow_blank=True, default="", help_text=_("MySQLでは空（DB名がスキーマ）")
    )
    name = serializers.CharField(max_length=128)
    description = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    columns = serializers.DictField(
        child=serializers.CharField(max_length=1000, allow_blank=True),
        required=False,
        default=dict,
        help_text=_("列の説明（列名 → 説明）。任意"),
    )

    def create(self, validated_data):
        raise NotImplementedError("版の一部として保存する")

    def update(self, instance, validated_data):
        raise NotImplementedError("版の一部として保存する")


class DatabaseConnectionSerializer(serializers.ModelSerializer):
    """DB接続の作成と表示。パスワードは書き込み専用で、応答には末尾の4文字だけを出す"""

    id = serializers.CharField(source="uid", read_only=True)
    extension = ExtensionField(ExtensionType.CONNECTOR)
    extension_name = serializers.CharField(read_only=True)
    uses_schemas = serializers.BooleanField(read_only=True, help_text=_("表の名前にスキーマがある種別か"))
    kind_default_schema = serializers.CharField(read_only=True, help_text=_("種別の既定のスキーマ"))
    port = serializers.IntegerField(
        min_value=1, max_value=65535, required=False, help_text=_("省略すると種別の既定のポート")
    )
    password = serializers.CharField(
        write_only=True,
        required=False,
        allow_blank=True,
        max_length=1000,
        help_text=_("更新では、送らなければ変更しない（ホスト・ポート・DB名を変えるときは必須）"),
        style={"input_type": "password"},
    )
    has_password = serializers.SerializerMethodField()
    password_hint = serializers.SerializerMethodField()
    connector_count = serializers.SerializerMethodField(help_text=_("この接続を使うConnectorの数"))
    created_by: "serializers.SlugRelatedField[Any]" = serializers.SlugRelatedField(slug_field="uid", read_only=True)

    class Meta:
        model = DatabaseConnection
        fields = [
            "id",
            "name",
            "extension",
            "extension_name",
            "uses_schemas",
            "kind_default_schema",
            "host",
            "port",
            "database",
            "username",
            "password",
            "has_password",
            "password_hint",
            "tls",
            "connect_timeout_seconds",
            "max_concurrency",
            "is_active",
            "connector_count",
            "created_by",
            "created",
            "updated",
        ]
        read_only_fields = ["created", "updated"]
        extra_kwargs = {
            "connect_timeout_seconds": {"min_value": 1, "max_value": 300},
            "max_concurrency": {"min_value": 1, "max_value": 1000},
        }

    def get_has_password(self, obj: DatabaseConnection) -> bool:
        return bool(obj.password)

    def get_password_hint(self, obj: DatabaseConnection) -> str:
        return obj.password.hint

    def get_connector_count(self, obj: DatabaseConnection) -> int:
        # 一覧・詳細は件数を注釈で付けて読む（DatabaseConnectionViewSet）。作成・更新の応答では数える
        count = getattr(obj, "connector_count", None)
        return count if count is not None else obj.connectors.filter(deleted=False).count()

    def validate_name(self, value: str) -> str:
        value = value.strip()
        others = DatabaseConnection.objects.filter(deleted=False, name=value)
        if self.instance:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            raise serializers.ValidationError(_("同じ名前の接続先があります"))
        return value

    def validate_host(self, value: str) -> str:
        value = value.strip()
        if not value or any(ch.isspace() or ch in ",;{}/" for ch in value):
            raise serializers.ValidationError(_("ホスト名かIPアドレスを入力してください"))
        return value

    def validate_database(self, value: str) -> str:
        return value.strip()

    def validate_password(self, value: str) -> str:
        if value and not is_encryption_configured():
            raise serializers.ValidationError(
                _("パスワードを保存するための暗号化の鍵（YORIKI_SECRET_ENCRYPTION_KEYS）が設定されていません")
            )
        return value

    def validate(self, attrs):
        if self.instance is None:
            attrs.setdefault("port", registry.config_default(attrs["extension"], "port"))
            if attrs["port"] is None:
                raise serializers.ValidationError({"port": _("ポートを入力してください")})
            if not attrs.get("password"):
                raise serializers.ValidationError({"password": _("パスワードを入力してください")})
            return attrs
        # 登録済みのパスワードを別のサーバーへ送らないよう、接続先を変えるときは入れ直してもらう
        moved = any(name in attrs and attrs[name] != getattr(self.instance, name) for name in ADDRESS_FIELDS)
        if moved and not attrs.get("password"):
            raise serializers.ValidationError(
                {"password": _("ホスト・ポート・DB名を変えるときは、パスワードを入力し直してください")}
            )
        if not attrs.get("password", True):
            attrs.pop("password")  # 空文字は「変更しない」
        return attrs

    @transaction.atomic
    def update(self, instance: DatabaseConnection, validated_data) -> DatabaseConnection:
        # validate() は取得した時点の値で比べている。同時に別の要求が接続先を変えていても、パスワードなしで
        # 接続先を変えさせないよう、行をロックして最新の値で比べ直す
        latest = DatabaseConnection.objects.select_for_update().get(pk=instance.pk)
        if latest.deleted:
            raise Conflict()
        moved = any(name in validated_data and validated_data[name] != getattr(latest, name) for name in ADDRESS_FIELDS)
        if moved and "password" not in validated_data:
            raise serializers.ValidationError(
                {"password": _("ホスト・ポート・DB名を変えるときは、パスワードを入力し直してください")}
            )
        # ロックした最新の行に当てて保存し、それを返す（取得した後に他の要求が変えた項目を、応答でも古くしない）
        for name, value in validated_data.items():
            setattr(latest, name, value)
        latest.save(update_fields=[*validated_data, "updated"])
        return latest


# 接続先。変えるときはパスワードを入れ直す
ADDRESS_FIELDS = ("host", "port", "database")


class DatabaseConnectionUpdateSerializer(DatabaseConnectionSerializer):
    """DB接続の更新。種別は変えられない（SQLの方言と既定のスキーマの意味が変わるため）"""

    extension = ExtensionField(ExtensionType.CONNECTOR, read_only=True)

    class Meta(DatabaseConnectionSerializer.Meta):
        read_only_fields = ["created", "updated"]


class MinimumDatabaseConnectionSerializer(serializers.ModelSerializer):
    """Connectorの応答に載せる接続先。ホスト・ポート・DB名は、接続先を見る（か変える）permissionを持つ人にだけ出す
    （Connectorは所属だけで見られるので、接続先の詳細をpermissionの判定を通さずに出さない）"""

    id = serializers.CharField(source="uid", read_only=True)
    extension_name = serializers.CharField(read_only=True)
    uses_schemas = serializers.BooleanField(read_only=True, help_text=_("表の名前にスキーマがある種別か"))
    kind_default_schema = serializers.CharField(read_only=True, help_text=_("種別の既定のスキーマ"))
    host = serializers.CharField(read_only=True, allow_null=True, help_text=_("接続先を見る権限がなければnull"))
    port = serializers.IntegerField(read_only=True, allow_null=True, help_text=_("接続先を見る権限がなければnull"))
    database = serializers.CharField(read_only=True, allow_null=True, help_text=_("接続先を見る権限がなければnull"))

    ADDRESS = ("host", "port", "database")

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if not (user and any(user.has_perm(f"connector.{k}_databaseconnection") for k in ("view", "change"))):
            data.update(dict.fromkeys(self.ADDRESS))
        return data

    class Meta:
        model = DatabaseConnection
        fields = [
            "id",
            "name",
            "extension",
            "extension_name",
            "uses_schemas",
            "kind_default_schema",
            "host",
            "port",
            "database",
            "connect_timeout_seconds",
            "is_active",
        ]
        read_only_fields = fields


class ConnectorSerializer(serializers.ModelSerializer):
    """Connectorの作成と表示。境界（公開する表、上限、機密のフラグ）は現在の版の値を平らに出す。

    境界を変えて保存すると、サーバーが新しい版を作る。更新では、編集を始めた時点の `version` を送り、
    その間に他の人が版を作っていたら409になる。使うDB接続は作成した後は変えられない。

    範囲（部門・全社・システム）と部門は作成時に決め、更新では変えない（authorization.md §5.2）。作成・編集は
    所属を問わず、permissionだけで判定する
    """

    id = serializers.CharField(source="uid", read_only=True)
    connection: "serializers.SlugRelatedField[DatabaseConnection]" = serializers.SlugRelatedField(
        slug_field="uid", queryset=DatabaseConnection.objects.filter(deleted=False), help_text=_("使う接続先")
    )
    connection_info = MinimumDatabaseConnectionSerializer(source="connection", read_only=True)
    extension = serializers.CharField(source="connection.extension", read_only=True)
    extension_name = serializers.CharField(source="connection.extension_name", read_only=True)
    version = serializers.IntegerField(
        source="version_number",
        min_value=0,
        required=False,
        help_text=_("現在の版。更新では、編集を始めた時点の値を送る（作成では送らない）"),
    )
    # 境界は現在の版の項目。入力は validated_data["current_version"] にまとまる
    description = serializers.CharField(
        source="current_version.description",
        max_length=5000,
        required=False,
        allow_blank=True,
        default="",
        help_text=_("エージェントに見せる、このConnectorの説明"),
    )
    default_schema = serializers.CharField(
        source="current_version.default_schema",
        max_length=128,
        required=False,
        allow_blank=True,
        help_text=_("表の名前にスキーマを書かなかったときのスキーマ。省略すると種別の既定（public、dbo）"),
    )
    tables = ConnectorTableEntrySerializer(source="current_version.tables", many=True, required=False, default=list)
    max_rows = serializers.IntegerField(
        source="current_version.max_rows", min_value=1, max_value=1_000_000, required=False, default=1000
    )
    max_result_bytes = serializers.IntegerField(
        source="current_version.max_result_bytes",
        min_value=1024,
        max_value=1024 * 1024 * 1024,
        required=False,
        default=10 * 1024 * 1024,
    )
    timeout_seconds = serializers.IntegerField(
        source="current_version.timeout_seconds", min_value=1, max_value=3600, required=False, default=30
    )
    is_sensitive = serializers.BooleanField(
        source="current_version.is_sensitive",
        required=False,
        default=False,
        help_text=_("個人情報を主な中身とする範囲。ローカルLLMのモデルを使うタスク・会話にだけ割り当てる"),
    )
    change_reason = serializers.CharField(max_length=500, required=False, allow_blank=True, write_only=True)
    # 個人のものは本人が業務画面で接続したときに作る（design.md §4.9.7）ので、管理画面では選べない
    scope = serializers.ChoiceField(choices=SHARED_SCOPE_CHOICES, help_text=_("範囲。作成した後は変えられない"))
    scope_display = serializers.CharField(source="get_scope_display", read_only=True)
    department: "serializers.SlugRelatedField[Department]" = serializers.SlugRelatedField(
        slug_field="uid",
        queryset=Department.objects.active(),
        required=False,
        allow_null=True,
        help_text=_("部門の範囲では必須。作成した後は変えられない"),
    )
    department_info = MinimumDepartmentSerializer(source="department", read_only=True, allow_null=True)
    created_by: "serializers.SlugRelatedField[Any]" = serializers.SlugRelatedField(slug_field="uid", read_only=True)

    class Meta:
        model = Connector
        fields = [
            "id",
            "name",
            "connection",
            "connection_info",
            "extension",
            "extension_name",
            "is_active",
            "version",
            *VERSION_FIELDS,
            "change_reason",
            "scope",
            "scope_display",
            "department",
            "department_info",
            "created_by",
            "created",
            "updated",
        ]
        read_only_fields = ["created", "updated"]

    def validate_name(self, value: str) -> str:
        value = value.strip()
        others = Connector.objects.filter(deleted=False, name=value)
        if self.instance:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            raise serializers.ValidationError(_("同じ名前のConnectorがあります"))
        return value

    def validate_tables(self, value: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if len(value) > MAX_TABLES:
            raise serializers.ValidationError(_("公開する表・ビューは%(max)d件までです") % {"max": MAX_TABLES})
        for entry in value:
            entry["schema"] = entry.get("schema", "").strip()
            entry["name"] = entry["name"].strip()
        return value

    def _validate_scope(self, attrs) -> None:
        if self.instance is not None:
            return
        if attrs["scope"] == ConnectorScope.DEPARTMENT:
            if attrs.get("department") is None:
                raise serializers.ValidationError({"department": _("部門を選んでください")})
        else:
            attrs["department"] = None

    def validate(self, attrs):
        if self.instance is not None and "version_number" not in attrs:
            raise serializers.ValidationError({"version": _("編集を始めた時点の版を送ってください")})
        self._validate_scope(attrs)
        connection = attrs["connection"] if self.instance is None else self.instance.connection
        schemas = connection.uses_schemas
        kind_default_schema = connection.kind_default_schema
        errors: defaultdict[str, list[Any]] = defaultdict(list)
        content = attrs.get("current_version", {})
        if self.instance is None or "default_schema" in content:
            schema = content.get("default_schema", "").strip()
            if not schemas and schema:
                errors["default_schema"].append(
                    _("この種別では、既定のスキーマは指定できません（MySQL等、DB名がスキーマ）")
                )
            content["default_schema"] = schema or kind_default_schema
            attrs["current_version"] = content
        current = self.instance.current_version if self.instance else None
        default_schema = content.get("default_schema") or (current.default_schema if current else kind_default_schema)
        seen = set()
        for entry in content.get("tables", []):
            # MySQLのスキーマはDB名なので持たない。他はスキーマを省いた表を既定のスキーマにそろえる
            entry["schema"] = entry["schema"] or default_schema if schemas else ""
            key = (entry["schema"], entry["name"])
            if key in seen:
                errors["tables"].append(
                    _("同じ表・ビューが2回あります：%(name)s") % {"name": ".".join(filter(None, key))}
                )
            seen.add(key)
        if errors:
            raise serializers.ValidationError(errors)
        return attrs

    def _content(self, validated_data, current: ConnectorVersion | None) -> dict[str, Any]:
        """送られた項目を優先し、残りは現在の版の値で補う"""
        sent = validated_data.pop("current_version", {})
        return {name: sent[name] if name in sent else getattr(current, name) for name in VERSION_FIELDS}

    @transaction.atomic
    def create(self, validated_data) -> Connector:
        validated_data.pop("version_number", None)
        actor = validated_data.pop("created_by")
        change_reason = validated_data.pop("change_reason", "")
        # 同時にDB接続が削除されていないことを、行をロックして確かめる（削除の側も同じ行をロックする）
        connection = DatabaseConnection.objects.select_for_update().get(pk=validated_data["connection"].pk)
        if connection.deleted:
            raise serializers.ValidationError({"connection": _("接続先が削除されています")})
        content = self._content(validated_data, None)
        connector = Connector.create_with_version(
            actor=actor, change_reason=change_reason, content=content, **validated_data
        )
        return connector

    @transaction.atomic
    def update(self, instance: Connector, validated_data) -> Connector:
        try:
            instance.revise(
                actor=validated_data.pop("actor"),
                expected_version=validated_data.pop("version_number"),
                change_reason=validated_data.pop("change_reason", ""),
                **self._content(validated_data, instance.current_version),
            )
        except VersionConflict as exc:
            raise Conflict() from exc
        for name, value in validated_data.items():
            setattr(instance, name, value)
        # 変えた項目だけを保存する（取得した後に他の要求が変えた項目を書き戻さない。行は revise() でロックしている）
        instance.save(update_fields=[*validated_data, "current_version", "updated"])
        return instance


class ConnectorUpdateSerializer(ConnectorSerializer):
    """Connectorの更新。使うDB接続と範囲・部門は変えられないので、読み取り専用にする"""

    connection = serializers.SlugRelatedField(slug_field="uid", read_only=True)
    scope = serializers.ChoiceField(choices=SHARED_SCOPE_CHOICES, read_only=True)
    department = serializers.SlugRelatedField(slug_field="uid", read_only=True)

    class Meta(ConnectorSerializer.Meta):
        pass


class MinimumConnectorSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="uid", read_only=True)
    extension = serializers.CharField(source="connection.extension", read_only=True)
    extension_name = serializers.CharField(source="connection.extension_name", read_only=True)

    class Meta:
        model = Connector
        fields = ["id", "name", "extension", "extension_name", "is_active"]
        read_only_fields = fields


class AppConnectorSerializer(serializers.ModelSerializer):
    """利用者が会話で使えるConnector（入力欄の `@` の候補）。名前・説明・範囲・機密のフラグだけを返し、接続先や
    公開する表は返さない（authorization.md §7.2「候補のAPIと設定のAPIを分ける」）"""

    id = serializers.CharField(source="uid", read_only=True)
    extension_name = serializers.CharField(source="connection.extension_name", read_only=True)
    description = serializers.CharField(source="current_version.description", read_only=True)
    is_sensitive = serializers.BooleanField(
        source="current_version.is_sensitive",
        read_only=True,
        help_text=_("機密。ローカルLLMのモデルの会話でだけ使える"),
    )
    scope_display = serializers.CharField(source="get_scope_display", read_only=True)
    department_info = MinimumDepartmentSerializer(source="department", read_only=True, allow_null=True)

    class Meta:
        model = Connector
        fields = [
            "id",
            "name",
            "extension_name",
            "description",
            "is_sensitive",
            "scope",
            "scope_display",
            "department_info",
        ]
        read_only_fields = fields


class AppConnectorTableSerializer(serializers.Serializer):
    name = serializers.CharField(help_text=_("表の名前（スキーマがあれば `スキーマ.表`）"))
    description = serializers.CharField()


class AppConnectorDetailSerializer(AppConnectorSerializer):
    """使えるConnectorの詳細。Skillで使う表を宣言するときの候補に、公開する表の名前と説明を返す（列の説明・接続先は
    返さない）"""

    tables = serializers.SerializerMethodField()
    operations = serializers.ListField(child=serializers.ChoiceField(choices=Operation.choices), read_only=True)

    class Meta(AppConnectorSerializer.Meta):
        fields = [*AppConnectorSerializer.Meta.fields, "operations", "tables"]
        read_only_fields = fields

    @extend_schema_field(AppConnectorTableSerializer(many=True))
    def get_tables(self, obj: Connector) -> list[dict[str, str]]:
        version = obj.current_version
        if version is None:
            return []
        return [
            {
                "name": f"{t['schema']}.{t['name']}" if t.get("schema") else t["name"],
                "description": t.get("description", ""),
            }
            for t in version.tables
        ]


class ConnectorVersionSerializer(serializers.ModelSerializer):
    """版の表示（履歴）"""

    id = serializers.CharField(source="uid", read_only=True)
    tables = ConnectorTableEntrySerializer(many=True, read_only=True)
    created_by: "serializers.SlugRelatedField[Any]" = serializers.SlugRelatedField(slug_field="uid", read_only=True)

    class Meta:
        model = ConnectorVersion
        fields = ["id", "number", *VERSION_FIELDS, "change_reason", "created_by", "created"]
        read_only_fields = fields


# --- 操作 ---


class ConnectorCheckSerializer(serializers.Serializer):
    """接続の確認の結果"""

    ok = serializers.BooleanField(read_only=True)
    detail = serializers.CharField(read_only=True, help_text=_("失敗の理由。成功したら空文字"))


class ConnectorColumnSerializer(serializers.Serializer):
    name = serializers.CharField(read_only=True)
    type = serializers.CharField(read_only=True)
    description = serializers.CharField(read_only=True)


class ConnectorTableSerializer(serializers.Serializer):
    """DBの表・ビューと列"""

    schema = serializers.CharField(read_only=True)
    name = serializers.CharField(read_only=True)
    kind = serializers.ChoiceField(choices=["table", "view"], read_only=True)
    description = serializers.CharField(read_only=True)
    columns = ConnectorColumnSerializer(many=True, read_only=True)


class ConnectorTablesSerializer(serializers.Serializer):
    """表・ビューの一覧の取得の結果"""

    ok = serializers.BooleanField(read_only=True)
    detail = serializers.CharField(read_only=True, help_text=_("失敗の理由。成功したら空文字"))
    tables = ConnectorTableSerializer(many=True, read_only=True)

    @staticmethod
    def build(tables: list[TableInfo] | None, detail: str = "") -> dict[str, Any]:
        return {"ok": tables is not None, "detail": detail, "tables": tables or []}


class ConnectorQuerySerializer(serializers.Serializer):
    """SELECT文の試し実行（管理画面）。エージェントと同じ検査・上限を通る"""

    sql = serializers.CharField(max_length=100_000, help_text=_("SELECT文。引数の場所は ? で書く"))
    params = serializers.ListField(child=serializers.JSONField(), required=False, default=list, max_length=MAX_PARAMS)

    def validate_params(self, value: list[Any]) -> list[Param]:
        for item in value:
            if not isinstance(item, str | int | float | bool) and item is not None:
                raise serializers.ValidationError(_("引数は、文字・数値・真偽値・nullにしてください"))
        return value

    def create(self, validated_data):
        raise NotImplementedError("Viewで実行する")

    def update(self, instance, validated_data):
        raise NotImplementedError("Viewで実行する")


class ConnectorQueryResultSerializer(serializers.Serializer):
    ok = serializers.BooleanField(read_only=True)
    error_kind = serializers.CharField(read_only=True, help_text=_("失敗の種類。成功したら空文字"))
    detail = serializers.CharField(read_only=True, help_text=_("失敗の理由。成功したら空文字"))
    sql = serializers.CharField(read_only=True, help_text=_("実際に実行したSQL（検査した構文木から作り直したもの）"))
    columns = serializers.ListField(child=serializers.CharField(), read_only=True)
    rows = serializers.SerializerMethodField(help_text=_("値は文字列にしたもの（NULLは空文字）"))
    row_count = serializers.IntegerField(read_only=True)
    truncated = serializers.BooleanField(read_only=True, help_text=_("行数・サイズの上限で打ち切った"))
    preview_truncated = serializers.BooleanField(
        read_only=True, help_text=_("取得した行のうち、応答には先頭の行だけを載せた（row_count が取得した行数）")
    )
    csv_bytes = serializers.IntegerField(read_only=True)
    elapsed_ms = serializers.IntegerField(read_only=True)
    tables = serializers.ListField(child=serializers.CharField(), read_only=True)

    @extend_schema_field(serializers.ListField(child=serializers.ListField(child=serializers.CharField())))
    def get_rows(self, obj: dict[str, Any]) -> list[list[str]]:
        return [[to_text(v) for v in row] for row in obj["rows"]]

    @staticmethod
    def build(result: QueryResult | None, *, error_kind: str = "", detail: str = "") -> dict[str, Any]:
        if result is None:
            return {
                "ok": False,
                "error_kind": error_kind,
                "detail": detail,
                "sql": "",
                "columns": [],
                "rows": [],
                "row_count": 0,
                "truncated": False,
                "preview_truncated": False,
                "csv_bytes": 0,
                "elapsed_ms": 0,
                "tables": [],
            }
        return {
            "ok": True,
            "error_kind": "",
            "detail": "",
            "sql": result.sql,
            "columns": result.columns,
            "rows": result.rows,
            "row_count": result.row_count,
            "truncated": result.truncated,
            "preview_truncated": result.row_count > len(result.rows),
            "csv_bytes": result.csv_bytes,
            "elapsed_ms": result.elapsed_ms,
            "tables": list(result.tables),
        }


# --- 個人Connector（design.md §4.9.7） ---


class OAuthAppSerializer(serializers.ModelSerializer):
    """個人Connectorの連携先の作成と表示。client secretは書き込み専用で、応答には末尾の4文字だけを出す"""

    id = serializers.CharField(source="uid", read_only=True)
    service_display = serializers.CharField(source="get_service_display", read_only=True)
    client_secret = serializers.CharField(
        write_only=True,
        required=False,
        max_length=1000,
        help_text=_("作成では必須。更新では、送らなければ変更しない"),
    )
    has_client_secret = serializers.SerializerMethodField()
    client_secret_hint = serializers.SerializerMethodField()
    allowed_email_domains = serializers.ListField(
        child=serializers.CharField(max_length=253),
        allow_empty=False,
        help_text=_("接続できるアカウントのメールアドレスのドメイン（例：example.co.jp）"),
    )
    callback_url = serializers.SerializerMethodField(
        help_text=_("プロバイダのアプリの登録に、リダイレクトURIとして登録するURL")
    )
    created_by: "serializers.SlugRelatedField[Any]" = serializers.SlugRelatedField(slug_field="uid", read_only=True)

    class Meta:
        model = OAuthApp
        fields = [
            "id",
            "service",
            "service_display",
            "client_id",
            "client_secret",
            "has_client_secret",
            "client_secret_hint",
            "tenant_id",
            "hosted_domain",
            "allowed_email_domains",
            "callback_url",
            "is_active",
            "created_by",
            "created",
            "updated",
        ]
        read_only_fields = ["created", "updated"]

    def get_has_client_secret(self, obj: OAuthApp) -> bool:
        return bool(obj.client_secret)

    def get_client_secret_hint(self, obj: OAuthApp) -> str:
        return obj.client_secret.hint

    def get_callback_url(self, obj: OAuthApp) -> str:
        return callback_url(self.context["request"])

    def validate_service(self, value: str) -> str:
        if OAuthApp.objects.filter(deleted=False, service=value).exists():
            raise serializers.ValidationError(_("この種類の連携先はすでにあります"))
        return value

    def validate_client_id(self, value: str) -> str:
        return value.strip()

    def validate_client_secret(self, value: str) -> str:
        value = value.strip()
        if not value:
            raise serializers.ValidationError(_("client secretを入力してください"))
        if not is_encryption_configured():
            raise serializers.ValidationError(
                _("client secretを保存するための暗号化の鍵（YORIKI_SECRET_ENCRYPTION_KEYS）が設定されていません")
            )
        return value

    def validate_tenant_id(self, value: str) -> str:
        return value.strip()

    def validate_hosted_domain(self, value: str) -> str:
        value = value.strip().lower()
        if value and not DOMAIN_RE.match(value):
            raise serializers.ValidationError(_("ドメインの形式が正しくありません"))
        return value

    def validate_allowed_email_domains(self, value: list[str]) -> list[str]:
        domains = list(dict.fromkeys(d.strip().lower().lstrip("@") for d in value if d.strip()))
        if not domains:
            raise serializers.ValidationError(_("ドメインを1つ以上入力してください"))
        invalid = [d for d in domains if not DOMAIN_RE.match(d)]
        if invalid:
            raise serializers.ValidationError(_("ドメインの形式が正しくありません：%s") % "、".join(invalid))
        return domains

    def validate(self, attrs):
        # 種類は作成時だけ入力できる。更新（OAuthAppUpdateSerializer）では既存の値で検証する
        service = attrs.get("service", getattr(self.instance, "service", None))
        tenant_id = attrs.get("tenant_id", getattr(self.instance, "tenant_id", ""))
        hosted_domain = attrs.get("hosted_domain", getattr(self.instance, "hosted_domain", ""))

        errors = defaultdict(list)
        if self.instance is None and not attrs.get("client_secret"):
            errors["client_secret"].append(_("client secretを入力してください"))
        if service == OAuthService.MICROSOFT:
            # テナントを固定しないと、他社や私物のMicrosoftアカウントも接続できてしまう
            if not tenant_id:
                errors["tenant_id"].append(_("Microsoftでは、テナントIDを入力してください"))
            if hosted_domain:
                errors["hosted_domain"].append(_("この種類では、Workspaceのドメインを指定できません"))
        if service == OAuthService.GOOGLE:
            # hdを確かめないと、私物のGoogleアカウントも接続できてしまう
            if not hosted_domain:
                errors["hosted_domain"].append(_("Googleでは、Workspaceのドメインを入力してください"))
            if tenant_id:
                errors["tenant_id"].append(_("この種類では、テナントIDを指定できません"))
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class OAuthAppUpdateSerializer(OAuthAppSerializer):
    """連携先の更新。種類は変えられないので、読み取り専用にする"""

    class Meta(OAuthAppSerializer.Meta):
        read_only_fields = ["service", "created", "updated"]


class PersonalConnectorInfoSerializer(serializers.Serializer):
    id = serializers.CharField()
    name = serializers.CharField()
    description = serializers.CharField()


class PersonalServiceSerializer(serializers.Serializer):
    """本人の個人Connector（サービスごと）。連携先が有効なサービスと、本人が接続した・個人Connectorを持つサービスを返す"""

    service = serializers.ChoiceField(choices=OAuthService.choices)
    service_display = serializers.CharField()
    available = serializers.BooleanField(help_text=_("連携先が有効で、接続できる"))
    status = serializers.ChoiceField(
        choices=OAuthTokenStatus.choices, allow_null=True, help_text=_("接続していなければnull")
    )
    usable = serializers.BooleanField(help_text=_("接続していて、使える状態（連携先も有効）"))
    account_email = serializers.CharField(allow_blank=True, help_text=_("接続したアカウント"))
    connected = serializers.DateTimeField(allow_null=True, help_text=_("接続した日時（再接続で更新する）"))
    connector = PersonalConnectorInfoSerializer(
        allow_null=True, help_text=_("個人Connector（初めて接続したときに作る）")
    )


class PersonalConnectorUpdateSerializer(serializers.Serializer):
    """個人Connectorの名前と説明の変更（説明は版に入るので、変えると新しい版になる）"""

    name = serializers.CharField(max_length=100, required=False)
    description = serializers.CharField(max_length=2000, required=False, allow_blank=True)

    def validate_name(self, value: str) -> str:
        value = value.strip()
        if not value:
            raise serializers.ValidationError(_("名前を入力してください"))
        connector: Connector = self.context["connector"]
        if (
            Connector.objects.filter(
                scope=ConnectorScope.PERSONAL, owner_id=connector.owner_id, deleted=False, name=value
            )
            .exclude(pk=connector.pk)
            .exists()
        ):
            raise serializers.ValidationError(_("同じ名前の個人Connectorがあります"))
        return value


class OAuthAuthorizationSerializer(serializers.Serializer):
    authorization_url = serializers.CharField(help_text=_("同意の画面のURL。画面ごとこのURLへ移る"))
