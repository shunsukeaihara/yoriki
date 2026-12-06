import logging
from urllib.parse import urlencode

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Q
from django.http import HttpRequest, HttpResponseRedirect
from django.utils.translation import gettext_lazy as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django_filters import rest_framework as filters
from drf_spectacular.utils import OpenApiParameter, OpenApiResponse, extend_schema, extend_schema_view
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound
from rest_framework.generics import get_object_or_404
from rest_framework.mixins import ListModelMixin, RetrieveModelMixin
from rest_framework.response import Response
from rest_framework.status import HTTP_204_NO_CONTENT
from rest_framework.viewsets import GenericViewSet, ModelViewSet, ReadOnlyModelViewSet

from user.models import Department, User
from user.serializers import MinimumDepartmentSerializer
from utils.exceptions import Conflict
from utils.permissions import AppUser, ModelPermissions
from utils.views import SoftDeleteMixin

from . import oauth
from .adapters import get_adapter
from .errors import ConnectorError
from .limits import connection_slot, run_holding
from .models import (
    VERSION_FIELDS,
    Connector,
    ConnectorScope,
    ConnectorVersion,
    DatabaseConnection,
    OAuthApp,
    OAuthService,
    UserOAuthToken,
)
from .serializers import (
    AppConnectorDetailSerializer,
    AppConnectorSerializer,
    ConnectorCheckSerializer,
    ConnectorQueryResultSerializer,
    ConnectorQuerySerializer,
    ConnectorSerializer,
    ConnectorTablesSerializer,
    ConnectorUpdateSerializer,
    ConnectorVersionSerializer,
    DatabaseConnectionSerializer,
    DatabaseConnectionUpdateSerializer,
    MinimumDatabaseConnectionSerializer,
    OAuthAppSerializer,
    OAuthAppUpdateSerializer,
    OAuthAuthorizationSerializer,
    PersonalConnectorUpdateSerializer,
    PersonalServiceSerializer,
)

logger = logging.getLogger(__name__)

# 試し実行の応答に載せる行数。行数・サイズの上限はConnectorの版の値で、エージェントと同じ
PREVIEW_ROWS = 200
# 管理画面の操作（接続の確認、表の一覧、説明、試し実行）で、接続の同時実行の枠が空くのを待つ上限（秒）
PREVIEW_WAIT_SECONDS = 10
# 表の一覧と接続の確認に見込む時間（秒）。接続のタイムアウトに足して、枠の期限にする
CATALOG_SECONDS = 30


def in_slot(connection: DatabaseConnection, request, hold_seconds: int, operation):
    """管理画面の操作も、エージェントの操作と同じ接続の同時実行数の上限の中で行う（design.md §4.9.5）"""
    with connection_slot(
        connection, f"manage:{request.user.uid}", hold_seconds=hold_seconds, wait_seconds=PREVIEW_WAIT_SECONDS
    ) as renew:
        return run_holding(operation, renew)


class DatabaseConnectionFilter(filters.FilterSet):
    name = filters.CharFilter(label=_("名前"), lookup_expr="icontains")
    extension = filters.CharFilter(label=_("種別"))

    class Meta:
        model = DatabaseConnection
        fields = ["name", "extension", "is_active"]


class ConnectorFilter(filters.FilterSet):
    name = filters.CharFilter(label=_("名前"), lookup_expr="icontains")
    connection = filters.CharFilter(label=_("接続先"), field_name="connection__uid")
    extension = filters.CharFilter(label=_("種別"), field_name="connection__extension")
    is_sensitive = filters.BooleanFilter(label=_("機密"), field_name="current_version__is_sensitive")
    scope = filters.ChoiceFilter(label=_("範囲"), choices=ConnectorScope.choices)
    department = filters.CharFilter(label=_("部門"), field_name="department__uid")

    class Meta:
        model = Connector
        fields = ["name", "connection", "extension", "is_active", "is_sensitive", "scope", "department"]


CONFLICT = OpenApiResponse(description="他の変更と競合した（編集を始めた後に、別の版ができている）")


@extend_schema(
    description="DB接続の管理API（DB接続の標準のpermissionで判定する）", tags=["manage/connector/database_connection"]
)
@extend_schema_view(
    update=extend_schema(request=DatabaseConnectionUpdateSerializer, responses=DatabaseConnectionSerializer),
    partial_update=extend_schema(request=DatabaseConnectionUpdateSerializer, responses=DatabaseConnectionSerializer),
)
class DatabaseConnectionViewSet(SoftDeleteMixin, ModelViewSet):
    """社内DBの接続先と資格情報。接続先を変えるときはパスワードを入れ直す。変えると、この接続を使うConnectorの
    次の操作から効く（design.md §4.9.1）。

    操作ごとに `connector.<view|add|change|delete>_databaseconnection` で判定する（基盤管理者はすべて持つ）
    """

    permission_classes = [ModelPermissions]
    # 接続の確認と表の一覧は、資格情報を見せずに接続先へつなぐだけなので、見る権限で行える
    action_permissions = {"check": "view", "tables": "view"}
    lookup_field = "uid"
    queryset = (
        DatabaseConnection.objects.filter(deleted=False)
        .select_related("created_by")
        .annotate(connector_count=Count("connectors", filter=Q(connectors__deleted=False)))
    )
    serializer_class = DatabaseConnectionSerializer
    filterset_class = DatabaseConnectionFilter
    search_fields = ("name", "host", "database")
    ordering = ("name", "pk")

    def get_serializer_class(self):
        # 更新では種別を変えられない
        if self.action in ("update", "partial_update"):
            return DatabaseConnectionUpdateSerializer
        return super().get_serializer_class()

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance: DatabaseConnection):
        # Connectorの作成と同じ行をロックし、削除と同時に作られたConnectorを見落とさない
        locked = DatabaseConnection.objects.select_for_update().get(pk=instance.pk)
        if locked.connectors.filter(deleted=False).exists():
            raise Conflict(_("この接続先を使っているConnectorがあるため、削除できません"))
        super().perform_destroy(locked)

    @extend_schema(
        description="接続先に接続して、ホスト・認証・DB名が正しいかを確かめる",
        request=None,
        responses=ConnectorCheckSerializer,
    )
    @action(detail=True, methods=["post"], serializer_class=ConnectorCheckSerializer)
    def check(self, request, *args, **kwargs):
        connection = self.get_object()
        try:
            in_slot(connection, request, connection.connect_timeout_seconds, get_adapter(connection).check)
            result = {"ok": True, "detail": ""}
        except ConnectorError as exc:
            result = {"ok": False, "detail": exc.message}
        return Response(self.get_serializer(result).data)

    @extend_schema(
        description="接続先のアカウントが読める表・ビューと列の一覧。Connectorで公開する表を選ぶために使う",
        request=None,
        responses=ConnectorTablesSerializer,
    )
    @action(detail=True, methods=["get"], serializer_class=ConnectorTablesSerializer)
    def tables(self, request, *args, **kwargs):
        connection = self.get_object()
        hold = connection.connect_timeout_seconds + CATALOG_SECONDS
        try:
            result = ConnectorTablesSerializer.build(
                in_slot(connection, request, hold, get_adapter(connection).list_tables)
            )
        except ConnectorError as exc:
            result = ConnectorTablesSerializer.build(None, exc.message)
        return Response(self.get_serializer(result).data)


@extend_schema(description="Connectorの管理API（permissionで判定する）", tags=["manage/connector"])
@extend_schema_view(
    update=extend_schema(request=ConnectorUpdateSerializer, responses={200: ConnectorSerializer, 409: CONFLICT}),
    partial_update=extend_schema(
        request=ConnectorUpdateSerializer, responses={200: ConnectorSerializer, 409: CONFLICT}
    ),
)
class ConnectorViewSet(SoftDeleteMixin, ModelViewSet):
    """エージェントが扱える範囲（境界）を決める（design.md §4.9.1）。部門・全社・システムのConnectorを全件扱う。

    基盤の管理なので、所属を問わず `connector.<view|add|change|delete>_connector` だけで判定する
    （authorization.md §5.2）。試し実行は接続先のデータを読むので、編集の権限で行う。

    境界（公開する表、上限、機密のフラグ）を変えて保存すると新しい版ができ、実行中のRunにも次の操作から効く。
    接続の確認と表の一覧は、使うDB接続の操作（DatabaseConnectionViewSet）で行う
    """

    permission_classes = [ModelPermissions]
    action_permissions = {
        "describe": "view",
        "query": "change",
        # 公開する表を選ぶための、接続先の表の一覧（接続先のpermissionがなくても、Connectorを編集できるように）
        "tables": "change",
        # 作成と一覧の絞り込みで選ぶ接続先・部門の一覧（名前だけ。接続先の設定は返さない）
        "connections": "view",
        "departments": "view",
    }
    lookup_field = "uid"
    # 個人のものは本人だけが見る（authorization.md §5.2）
    queryset = (
        Connector.objects.filter(deleted=False)
        .exclude(scope=ConnectorScope.PERSONAL)
        .select_related("created_by", "current_version", "connection", "department")
    )
    serializer_class = ConnectorSerializer
    filterset_class = ConnectorFilter
    search_fields = ("name",)
    ordering = ("name", "pk")

    def get_usable_object(self) -> Connector:
        """接続先のDBにつなぐ操作（説明、試し実行）の対象。無効なConnector・接続先、版のないものでは断る"""
        connector = self.get_object()
        if not connector.in_service():
            raise Conflict(_("このConnectorか接続先が無効なため、使えません"))
        return connector

    def get_serializer_class(self):
        # 更新では使うDB接続を変えられない
        if self.action in ("update", "partial_update"):
            return ConnectorUpdateSerializer
        return super().get_serializer_class()

    def perform_create(self, serializer):
        # Connectorと最初の版は ConnectorSerializer.create() の transaction で作る
        serializer.save(created_by=self.request.user)

    def perform_update(self, serializer):
        serializer.save(actor=self.request.user)

    @extend_schema(
        description="使う接続先のアカウントが読める表・ビューと列の一覧。公開する表を選ぶために使う",
        request=None,
        responses=ConnectorTablesSerializer,
    )
    @action(detail=True, methods=["get"], serializer_class=ConnectorTablesSerializer)
    def tables(self, request, *args, **kwargs):
        connection = self.get_object().connection
        hold = connection.connect_timeout_seconds + CATALOG_SECONDS
        try:
            result = ConnectorTablesSerializer.build(
                in_slot(connection, request, hold, get_adapter(connection).list_tables)
            )
        except ConnectorError as exc:
            result = ConnectorTablesSerializer.build(None, exc.message)
        return Response(self.get_serializer(result).data)

    @extend_schema(
        description="Connectorの作成と一覧の絞り込みで選べる、有効な接続先の一覧（`search` で名前を絞り込む）",
        request=None,
        responses=MinimumDatabaseConnectionSerializer(many=True),
        parameters=[OpenApiParameter("search", str, description="名前の一部")],
    )
    @action(
        detail=False,
        methods=["get"],
        serializer_class=MinimumDatabaseConnectionSerializer,
        filterset_class=None,
        search_fields=None,
    )
    def connections(self, request, *args, **kwargs):
        qs = DatabaseConnection.objects.filter(deleted=False, is_active=True).order_by("name", "pk")
        if search := request.query_params.get("search", "").strip():
            qs = qs.filter(name__icontains=search)
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @extend_schema(
        description="部門の範囲のConnectorの作成と一覧の絞り込みで選べる部門"
        "（有効なすべての部門。所属は問わない）。"
        "`search` で名前を絞り込む",
        request=None,
        responses=MinimumDepartmentSerializer(many=True),
        parameters=[OpenApiParameter("search", str, description="名前の一部")],
    )
    @action(
        detail=False,
        methods=["get"],
        serializer_class=MinimumDepartmentSerializer,
        filterset_class=None,
        search_fields=None,
    )
    def departments(self, request, *args, **kwargs):
        qs = Department.objects.active().order_by("name", "pk")
        if search := request.query_params.get("search", "").strip():
            qs = qs.filter(name__icontains=search)
        page = self.paginate_queryset(qs)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)

    @extend_schema(
        description="公開している表・ビューの列と説明。エージェントの `datasource_describe` と同じ内容",
        request=None,
        responses=ConnectorTablesSerializer,
    )
    @action(detail=True, methods=["get"], serializer_class=ConnectorTablesSerializer)
    def describe(self, request, *args, **kwargs):
        connector = self.get_usable_object()
        assert connector.current_version is not None  # get_usable_object() が確かめた
        hold = connector.database_connection.connect_timeout_seconds + connector.current_version.timeout_seconds
        try:
            result = ConnectorTablesSerializer.build(
                in_slot(connector.database_connection, request, hold, get_adapter(connector).describe)
            )
        except ConnectorError as exc:
            result = ConnectorTablesSerializer.build(None, exc.message)
        return Response(self.get_serializer(result).data)

    @extend_schema(
        description="SELECT文を試しに実行する。エージェントの `datasource_query` と同じ検査・上限を通る。"
        f"応答の行は先頭の{PREVIEW_ROWS}行まで",
        request=ConnectorQuerySerializer,
        responses=ConnectorQueryResultSerializer,
    )
    @action(detail=True, methods=["post"], serializer_class=ConnectorQuerySerializer)
    def query(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        connector = self.get_usable_object()
        adapter = get_adapter(connector)
        sql, params = serializer.validated_data["sql"], serializer.validated_data["params"]
        assert connector.current_version is not None  # get_usable_object() が確かめた
        hold = connector.database_connection.connect_timeout_seconds + connector.current_version.timeout_seconds
        try:
            # 応答に載せる行だけをメモリに残す（上限までの全体を貯めない）
            result = in_slot(
                connector.database_connection, request, hold, lambda: adapter.query(sql, params, keep_rows=PREVIEW_ROWS)
            )
            data = ConnectorQueryResultSerializer.build(result)
        except ConnectorError as exc:
            data = ConnectorQueryResultSerializer.build(None, error_kind=exc.kind, detail=exc.message)
        return Response(ConnectorQueryResultSerializer(data).data)


class ConnectorMixin:
    """URLのconnectorを、削除されていないConnectorに限定して取得する"""

    kwargs: dict[str, str]

    @property
    def connector(self) -> Connector:
        if not hasattr(self, "_connector"):
            self._connector = get_object_or_404(
                Connector.objects.exclude(scope=ConnectorScope.PERSONAL), uid=self.kwargs["connector"], deleted=False
            )
        return self._connector

    def get_queryset(self):
        return super().get_queryset().filter(connector=self.connector)  # type: ignore[misc]


@extend_schema(description="Connectorの版の履歴", tags=["manage/connector/version"])
class ConnectorVersionViewSet(ConnectorMixin, ReadOnlyModelViewSet):
    permission_classes = [ModelPermissions]
    permission_model = Connector
    lookup_field = "number"  # 版番号で識別する子リソースの例外（backend-conventions.md §4.1）
    queryset = ConnectorVersion.objects.select_related("created_by")
    serializer_class = ConnectorVersionSerializer
    ordering = "-number"  # Connectorの中で一意


@extend_schema(
    description="会話で使えるConnector（入力欄の `@` の候補と、Skillで宣言するConnectorの候補）", tags=["app/connector"]
)
@extend_schema_view(
    list=extend_schema(
        parameters=[
            OpenApiParameter(
                "scope",
                int,
                description="4ならシステムのConnector（見る権限を持つ人だけ）。省けば会話で使えるもの",
            )
        ]
    )
)
class AppConnectorViewSet(ListModelMixin, RetrieveModelMixin, GenericViewSet):
    """依頼した人が会話で使えるConnector（部門のものは使える部門の人、全社のものは全員、個人のものは本人。
    authorization.md §5.2）。機密のものも返す（ローカルLLMのモデルの会話でだけ使える。画面で出し分ける）。

    システムのConnectorは会話では使わないが、システムのSkillに宣言する候補として、見る権限を持つ人（システムの
    Skillの管理者）に `scope=4` を付けたときだけ返す（authorization.md §5.4。詳細も同じ人だけ）"""

    permission_classes = [AppUser]
    queryset = Connector.objects.select_related("connection", "current_version", "department")
    serializer_class = AppConnectorSerializer
    lookup_field = "uid"
    search_fields = ("name",)
    ordering = ("name", "pk")

    def get_serializer_class(self):
        if self.action == "retrieve":
            return AppConnectorDetailSerializer
        return super().get_serializer_class()

    def get_queryset(self):
        user = self.request.user
        visible = Connector.objects.usable_by(user, personal=True)
        if user.has_perm("connector.view_connector"):
            visible = visible | Connector.objects.in_service().filter(scope=ConnectorScope.SYSTEM)
        qs = super().get_queryset().filter(pk__in=visible.values("pk"))
        if self.action == "list":
            system = self.request.query_params.get("scope") == str(ConnectorScope.SYSTEM)
            qs = qs.filter(scope=ConnectorScope.SYSTEM) if system else qs.exclude(scope=ConnectorScope.SYSTEM)
        return qs


@extend_schema(
    description="個人Connectorの連携先の管理API（permissionで判定する）", tags=["manage/connector/oauth_app"]
)
@extend_schema_view(
    update=extend_schema(request=OAuthAppUpdateSerializer, responses=OAuthAppSerializer),
    partial_update=extend_schema(request=OAuthAppUpdateSerializer, responses=OAuthAppSerializer),
)
class OAuthAppViewSet(SoftDeleteMixin, ModelViewSet):
    """個人Connectorの連携先（OAuthのアプリ）。種類ごとに1つ（design.md §4.9.7）。

    client secretを扱い、本人のファイルを読むtokenの発行元を決める。`connector.<view|add|change|delete>_oauthapp` で
    判定する（既定では基盤管理者だけが持つ）。無効にする・削除すると、その連携先で接続した個人Connectorは使えない
    """

    permission_classes = [ModelPermissions]
    lookup_field = "uid"
    queryset = OAuthApp.objects.filter(deleted=False).select_related("created_by")
    serializer_class = OAuthAppSerializer
    filterset_fields = ["service", "is_active"]
    ordering = ("created", "pk")

    def get_serializer_class(self):
        # 更新では種類を変えられない
        if self.action in ("update", "partial_update"):
            return OAuthAppUpdateSerializer
        return super().get_serializer_class()

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


@extend_schema(description="本人の個人Connector（接続・切断・名前と説明の変更）", tags=["app/personal_connector"])
class PersonalConnectorViewSet(GenericViewSet):
    """本人の個人Connector（design.md §4.9.7）。サービスごとに1つで、本人だけが見て、変える。

    接続は、`connect` で得た同意の画面のURLへ画面ごと移り、プロバイダから戻ったコールバック
    （`oauth_callback`）でtokenを保存して個人Connectorを作る
    """

    permission_classes = [AppUser]
    queryset = Connector.objects.none()  # スキーマの生成のため。中身は _entries() で作る
    lookup_field = "service"
    lookup_value_regex = "|".join(OAuthService.values)
    serializer_class = PersonalServiceSerializer
    pagination_class = None

    def _entries(self) -> list[dict]:
        user = self.request.user
        assert isinstance(user, User)  # AppUser で確かめた
        apps = {app.service: app for app in OAuthApp.objects.active()}
        tokens = {t.service: t for t in UserOAuthToken.objects.filter(user=user).select_related("app")}
        connectors = {
            c.service: c
            for c in Connector.objects.filter(scope=ConnectorScope.PERSONAL, owner=user, deleted=False).select_related(
                "current_version"
            )
        }
        entries = []
        for service in OAuthService:
            app, token, connector = apps.get(service), tokens.get(service), connectors.get(service)
            if app is None and token is None and connector is None:
                continue
            entries.append(
                {
                    "service": service.value,
                    "service_display": service.label,
                    "available": app is not None,
                    "status": token.status if token else None,
                    "usable": token is not None and token.is_usable(),
                    "account_email": token.account_email if token else "",
                    "connected": token.updated if token else None,
                    "connector": {
                        "id": connector.uid,
                        "name": connector.name,
                        "description": connector.current_version.description if connector.current_version else "",
                    }
                    if connector
                    else None,
                }
            )
        return entries

    def _entry(self, service: str) -> dict:
        for entry in self._entries():
            if entry["service"] == service:
                return entry
        raise NotFound()

    @extend_schema(responses=PersonalServiceSerializer(many=True))
    def list(self, request, *args, **kwargs):
        return Response(PersonalServiceSerializer(self._entries(), many=True).data)

    @extend_schema(request=PersonalConnectorUpdateSerializer, responses=PersonalServiceSerializer)
    @transaction.atomic
    def partial_update(self, request, service: str, *args, **kwargs):
        connector = get_object_or_404(
            Connector.objects.select_for_update(of=("self",)).select_related("current_version"),
            scope=ConnectorScope.PERSONAL,
            owner=request.user,
            service=service,
            deleted=False,
        )
        serializer = PersonalConnectorUpdateSerializer(data=request.data, context={"connector": connector})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "description" in data:
            assert connector.current_version is not None  # 接続したときに版を作る
            content = {name: getattr(connector.current_version, name) for name in VERSION_FIELDS}
            content["description"] = data["description"]
            connector.revise(actor=request.user, expected_version=connector.version_number, **content)
        if "name" in data and data["name"] != connector.name:
            connector.name = data["name"]
            connector.save(update_fields=["name", "updated"])
        return Response(PersonalServiceSerializer(self._entry(service)).data)

    @extend_schema(
        description="接続を始める。返したURL（同意の画面）へ画面ごと移る。接続し直すときも同じ",
        request=None,
        responses={200: OAuthAuthorizationSerializer, 409: OpenApiResponse(description="連携先がないか無効")},
    )
    @action(detail=True, methods=["post"])
    def connect(self, request, service: str, *args, **kwargs):
        app = OAuthApp.objects.active().filter(service=service).first()
        if app is None:
            raise Conflict(_("このサービスの連携先が登録されていないか、無効です"))
        return Response(OAuthAuthorizationSerializer({"authorization_url": oauth.authorization_url(request, app)}).data)

    @extend_schema(
        description="切断する。プロバイダでtokenを失効させ（Googleだけ。失敗しても続ける）、保存したtokenを消す。"
        "個人Connectorは残り、接続し直すと同じものに戻る",
        request=None,
        responses={204: None},
    )
    @action(detail=True, methods=["post"])
    def disconnect(self, request, service: str, *args, **kwargs):
        token = UserOAuthToken.objects.filter(user=request.user, service=service).first()
        if token is not None:
            oauth.disconnect(token)
        return Response(status=HTTP_204_NO_CONTENT)


def _connectors_page(**params: str) -> HttpResponseRedirect:
    return HttpResponseRedirect(f"/connectors?{urlencode(params)}")


@never_cache
@require_GET
def oauth_callback(request: HttpRequest) -> HttpResponseRedirect:
    """プロバイダの同意の画面から戻る口（design.md §4.9.7）。結果は業務画面の `/connectors` へURLの引数で返す。

    ログインしたセッション（Cookie）で本人を決める。接続を始めたセッションと違えば `state` が見つからず断る
    """
    user = request.user
    if not user.is_authenticated or not user.is_active:
        return HttpResponseRedirect(settings.LOGIN_URL)
    try:
        token = oauth.complete(
            request,
            state=request.GET.get("state", ""),
            code=request.GET.get("code", ""),
            error=request.GET.get("error", ""),
        )
    except oauth.OAuthError as exc:
        if exc.code not in ("denied", "account"):
            logger.warning("個人Connectorの接続に失敗した: %s", exc)
        return _connectors_page(oauth_error="exchange" if exc.code == "invalid_grant" else exc.code)
    return _connectors_page(connected=token.service)
