"""個人Connector（design.md §4.9.7）：連携先の管理、OAuthの接続、tokenの更新と切断"""

import base64
import json
import threading
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from django.db import connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from connector import oauth
from connector.factories import ConnectorFactory
from connector.models import (
    Connector,
    ConnectorAction,
    ConnectorScope,
    OAuthApp,
    OAuthService,
    OAuthTokenStatus,
    UserOAuthToken,
)
from user.factories import UserFactory
from utils.testing import wait_for_lock_waiter

OAUTH_APPS = "/api/v1/oauth_apps/"
PERSONAL = "/api/app/v1/personal_connectors/"
CALLBACK = "/api/connector/oauth/callback/"
DRIVE = "https://www.googleapis.com/auth/drive.readonly"


def make_app(service: str = OAuthService.GOOGLE, **fields) -> OAuthApp:
    defaults = {
        "client_id": f"{service}-client",
        "client_secret": "app-secret-1234",
        "allowed_email_domains": ["example.co.jp"],
        "created_by": UserFactory.create(),
    }
    if service == OAuthService.GOOGLE:
        defaults["hosted_domain"] = "example.co.jp"
    else:
        defaults["tenant_id"] = "tenant-1"
    defaults.update(fields)
    return OAuthApp.objects.create(service=service, **defaults)


def id_token(**claims) -> str:
    def part(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256'})}.{part(claims)}.signature"


GOOGLE_CLAIMS = {"email": "taro@example.co.jp", "email_verified": True, "hd": "example.co.jp"}
MICROSOFT_CLAIMS = {"preferred_username": "Taro@example.co.jp", "tid": "tenant-1"}


def token_response(claims: dict | None = None, **overrides) -> dict:
    body = {
        "access_token": "access-1",
        "refresh_token": "refresh-1",
        "expires_in": 3600,
        "scope": f"openid email {DRIVE}",
        "id_token": id_token(**(claims if claims is not None else GOOGLE_CLAIMS)),
    }
    body.update(overrides)
    return body


class FakeProvider:
    """プロバイダのtokenの口と失効の口。受けた要求を記録し、決めた応答を返す"""

    def __init__(self, *responses: tuple[int, dict]):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.responses.pop(0) if self.responses else (200, {})
        return httpx.Response(status, json=body)

    def forms(self) -> list[dict[str, str]]:
        return [{k: v[0] for k, v in parse_qs(r.content.decode()).items()} for r in self.requests]


@pytest.fixture(name="provider")
def fixture_provider():
    fake = FakeProvider()
    with mock.patch.object(oauth.OAuthClient, "transport", httpx.MockTransport(fake)):
        yield fake


def login(user) -> APIClient:
    client = APIClient()
    client.force_login(user)
    return client


def start(client: APIClient, service: str = OAuthService.GOOGLE) -> dict[str, str]:
    res = client.post(f"{PERSONAL}{service}/connect/")
    assert res.status_code == 200, res.data
    url = urlparse(res.data["authorization_url"])
    return {k: v[0] for k, v in parse_qs(url.query).items()} | {"_endpoint": f"{url.netloc}{url.path}"}


def callback(client: APIClient, **params: str):
    return client.get(CALLBACK, params)


def redirect_params(res) -> dict[str, str]:
    assert res.status_code == 302
    url = urlparse(res["Location"])
    assert url.path == "/connectors"
    return {k: v[0] for k, v in parse_qs(url.query).items()}


@pytest.mark.django_db
class TestOAuthAppAPI:
    def test_create_google(self, api_client, platform_admin):
        api_client.force_login(platform_admin)
        res = api_client.post(
            OAUTH_APPS,
            {
                "service": "google",
                "client_id": " client ",
                "client_secret": "long-secret-abcd",
                "hosted_domain": "Example.co.jp",
                "allowed_email_domains": ["@example.co.jp"],
            },
            format="json",
        )
        assert res.status_code == 201, res.data
        assert "client_secret" not in res.data
        assert res.data["client_secret_hint"].endswith("abcd")
        assert res.data["callback_url"] == "http://testserver/api/connector/oauth/callback/"
        app = OAuthApp.objects.get(uid=res.data["id"])
        assert app.client_id == "client"
        assert app.hosted_domain == "example.co.jp"
        assert app.allowed_email_domains == ["example.co.jp"]
        assert app.client_secret.reveal() == "long-secret-abcd"

    @pytest.mark.parametrize(
        ("body", "field"),
        [
            ({"service": "google"}, "hosted_domain"),
            ({"service": "google", "hosted_domain": "example.co.jp", "tenant_id": "t"}, "tenant_id"),
            ({"service": "microsoft"}, "tenant_id"),
            ({"service": "microsoft", "tenant_id": "t", "hosted_domain": "example.co.jp"}, "hosted_domain"),
        ],
    )
    def test_fixes_the_company_account(self, api_client, platform_admin, body, field):
        """自社のアカウントだけを受け付けるため、Googleはドメイン、Microsoftはテナントが要る"""
        api_client.force_login(platform_admin)
        res = api_client.post(
            OAUTH_APPS,
            {"client_id": "c", "client_secret": "s", "allowed_email_domains": ["example.co.jp"], **body},
            format="json",
        )
        assert res.status_code == 400
        assert field in res.data

    def test_one_per_service(self, api_client, platform_admin):
        make_app()
        api_client.force_login(platform_admin)
        res = api_client.post(
            OAUTH_APPS,
            {
                "service": "google",
                "client_id": "c",
                "client_secret": "s",
                "hosted_domain": "example.co.jp",
                "allowed_email_domains": ["example.co.jp"],
            },
            format="json",
        )
        assert res.status_code == 400
        assert "service" in res.data

    def test_service_cannot_change(self, api_client, platform_admin):
        app = make_app()
        api_client.force_login(platform_admin)
        res = api_client.patch(f"{OAUTH_APPS}{app.uid}/", {"service": "microsoft", "is_active": False}, format="json")
        assert res.status_code == 200, res.data
        app.refresh_from_db()
        assert app.service == OAuthService.GOOGLE
        assert not app.is_active
        assert app.client_secret.reveal() == "app-secret-1234"  # 送らなければ変えない

    def test_requires_permission(self, api_client, app_user):
        api_client.force_login(app_user)
        assert api_client.get(OAUTH_APPS).status_code == 403


@pytest.mark.django_db
class TestConnect:
    def test_authorization_url(self, app_user):
        make_app()
        client = login(app_user)
        params = start(client)
        assert params["_endpoint"] == "accounts.google.com/o/oauth2/v2/auth"
        assert params["client_id"] == "google-client"
        assert params["redirect_uri"] == "http://testserver/api/connector/oauth/callback/"
        assert params["scope"] == f"openid email {DRIVE}"
        assert params["hd"] == "example.co.jp"
        assert params["access_type"] == "offline"
        assert params["code_challenge_method"] == "S256"
        assert params["state"] in client.session[oauth.SESSION_KEY]

    def test_microsoft_uses_the_tenant(self, app_user):
        make_app(OAuthService.MICROSOFT)
        params = start(login(app_user), OAuthService.MICROSOFT)
        assert params["_endpoint"] == "login.microsoftonline.com/tenant-1/oauth2/v2.0/authorize"
        assert "offline_access" in params["scope"].split()
        assert "https://graph.microsoft.com/Files.Read.All" in params["scope"].split()

    def test_without_app(self, app_user):
        make_app(is_active=False)
        assert login(app_user).post(f"{PERSONAL}google/connect/").status_code == 409

    def test_connect_creates_the_personal_connector(self, app_user, provider):
        make_app()
        client = login(app_user)
        params = start(client)
        provider.responses.append((200, token_response()))

        res = callback(client, state=params["state"], code="code-1")

        assert redirect_params(res) == {"connected": "google"}
        form = provider.forms()[0]
        assert form["grant_type"] == "authorization_code"
        assert form["code"] == "code-1"
        assert form["client_secret"] == "app-secret-1234"
        assert form["redirect_uri"] == "http://testserver/api/connector/oauth/callback/"
        assert oauth._pkce_challenge(form["code_verifier"]) == params["code_challenge"]

        token = UserOAuthToken.objects.get(user=app_user)
        assert token.account_email == "taro@example.co.jp"
        assert token.refresh_token.reveal() == "refresh-1"
        assert token.access_token.reveal() == "access-1"
        assert token.status == OAuthTokenStatus.ACTIVE
        assert token.expires is not None and token.expires > timezone.now() + timedelta(minutes=50)
        connector = Connector.objects.get(owner=app_user)
        assert connector.scope == ConnectorScope.PERSONAL
        assert connector.service == OAuthService.GOOGLE
        assert connector.connection is None
        assert connector.name == "Google Drive"
        assert connector.current_version is not None and connector.current_version.description
        assert connector.in_service()
        # 状態は使い終わったら消える（同じ戻りを2度受け付けない）
        assert params["state"] not in client.session[oauth.SESSION_KEY]
        assert redirect_params(callback(client, state=params["state"], code="code-1")) == {"oauth_error": "state"}

    def test_reconnect_returns_to_the_same_connector(self, app_user, provider):
        make_app()
        client = login(app_user)
        for n in (1, 2):
            params = start(client)
            provider.responses.append((200, token_response(refresh_token=f"refresh-{n}")))
            assert redirect_params(callback(client, state=params["state"], code="c")) == {"connected": "google"}
        assert Connector.objects.filter(owner=app_user).count() == 1
        assert UserOAuthToken.objects.get(user=app_user).refresh_token.reveal() == "refresh-2"

    def test_microsoft(self, app_user, provider):
        make_app(OAuthService.MICROSOFT)
        client = login(app_user)
        params = start(client, OAuthService.MICROSOFT)
        provider.responses.append(
            (200, token_response(MICROSOFT_CLAIMS, scope="Files.Read.All Sites.Read.All User.Read openid email"))
        )
        assert redirect_params(callback(client, state=params["state"], code="c")) == {"connected": "microsoft"}
        token = UserOAuthToken.objects.get(user=app_user)
        assert token.account_email == "taro@example.co.jp"
        assert Connector.objects.get(owner=app_user).name == "OneDrive・SharePoint"

    @pytest.mark.parametrize(
        ("service", "claims", "scope"),
        [
            # 私物のGoogleアカウント（Workspaceのドメインでない）
            (OAuthService.GOOGLE, {**GOOGLE_CLAIMS, "hd": None, "email": "taro@gmail.com"}, None),
            (OAuthService.GOOGLE, {**GOOGLE_CLAIMS, "hd": "other.co.jp"}, None),
            # Workspaceのドメインでも、許可していないメールアドレスのドメイン
            (OAuthService.GOOGLE, {**GOOGLE_CLAIMS, "email": "taro@sub.example.co.jp"}, None),
            (OAuthService.GOOGLE, {**GOOGLE_CLAIMS, "email_verified": False}, None),
            # 他のテナント
            (OAuthService.MICROSOFT, {**MICROSOFT_CLAIMS, "tid": "tenant-2"}, "Files.Read.All Sites.Read.All"),
        ],
    )
    def test_rejects_other_accounts(self, app_user, provider, service, claims, scope):
        make_app(service)
        client = login(app_user)
        params = start(client, service)
        provider.responses.append((200, token_response(claims, **({"scope": scope} if scope else {}))))
        assert redirect_params(callback(client, state=params["state"], code="c")) == {"oauth_error": "account"}
        assert not UserOAuthToken.objects.exists()
        assert not Connector.objects.filter(owner=app_user).exists()

    def test_rejects_missing_scope(self, app_user, provider):
        """Googleの同意の画面では、scopeごとに外せる"""
        make_app()
        client = login(app_user)
        params = start(client)
        provider.responses.append((200, token_response(scope="openid email")))
        assert redirect_params(callback(client, state=params["state"], code="c")) == {"oauth_error": "scope"}
        assert not UserOAuthToken.objects.exists()

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ({"error": "access_denied"}, "denied"),
            ({"state": "other", "code": "c"}, "state"),
            ({"state": "", "code": "c"}, "state"),
        ],
    )
    def test_errors(self, app_user, provider, query, expected):
        make_app()
        client = login(app_user)
        params = start(client)
        query = {"state": params["state"], **query}
        assert redirect_params(callback(client, **query)) == {"oauth_error": expected}
        assert not provider.requests

    def test_token_exchange_fails(self, app_user, provider):
        make_app()
        client = login(app_user)
        params = start(client)
        provider.responses.append((400, {"error": "invalid_grant"}))
        assert redirect_params(callback(client, state=params["state"], code="c")) == {"oauth_error": "exchange"}

    def test_app_disabled_meanwhile(self, app_user, provider):
        app = make_app()
        client = login(app_user)
        params = start(client)
        app.is_active = False
        app.save()
        assert redirect_params(callback(client, state=params["state"], code="c")) == {"oauth_error": "unavailable"}
        assert not provider.requests

    def test_other_session_cannot_finish(self, app_user, provider):
        """接続を始めたセッションでなければ、stateが見つからない"""
        make_app()
        params = start(login(app_user))
        other = login(UserFactory.create())
        assert redirect_params(callback(other, state=params["state"], code="c")) == {"oauth_error": "state"}

    def test_callback_requires_login(self, api_client):
        res = api_client.get(CALLBACK, {"state": "s", "code": "c"})
        assert res.status_code == 302
        assert res["Location"].startswith("/login")


def connect(user, service: str = OAuthService.GOOGLE, **token_fields) -> UserOAuthToken:
    app = OAuthApp.objects.filter(service=service, deleted=False).first() or make_app(service)
    fields = {
        "account_email": "taro@example.co.jp",
        "scopes": [DRIVE],
        "access_token": "access-1",
        "refresh_token": "refresh-1",
        "expires": timezone.now() + timedelta(hours=1),
    }
    fields.update(token_fields)
    return oauth.save_connection(user, app, **fields)


@pytest.mark.django_db
class TestPersonalConnectors:
    def test_list(self, app_user):
        assert login(app_user).get(PERSONAL).data == []
        make_app(OAuthService.MICROSOFT)
        connect(app_user)
        data = login(app_user).get(PERSONAL).data
        assert [e["service"] for e in data] == ["google", "microsoft"]
        google, microsoft = data
        assert google["usable"] and google["available"]
        assert google["status"] == OAuthTokenStatus.ACTIVE
        assert google["account_email"] == "taro@example.co.jp"
        assert google["connector"]["name"] == "Google Drive"
        assert microsoft["available"] and not microsoft["usable"]
        assert microsoft["status"] is None and microsoft["connector"] is None

    def test_list_keeps_a_service_whose_app_is_disabled(self, app_user):
        """連携先を無効にしても、本人は自分の接続を見て切断できる"""
        connect(app_user)
        OAuthApp.objects.update(is_active=False)
        (entry,) = login(app_user).get(PERSONAL).data
        assert not entry["available"] and not entry["usable"]
        assert entry["status"] == OAuthTokenStatus.ACTIVE

    def test_others_are_not_listed(self, app_user, other_user):
        connect(other_user)
        (entry,) = login(app_user).get(PERSONAL).data
        assert entry["status"] is None and entry["connector"] is None

    def test_rename_and_describe(self, app_user):
        connect(app_user)
        res = login(app_user).patch(
            f"{PERSONAL}google/", {"name": "仕事のDrive", "description": "提案書"}, format="json"
        )
        assert res.status_code == 200, res.data
        assert res.data["connector"] == {
            "id": res.data["connector"]["id"],
            "name": "仕事のDrive",
            "description": "提案書",
        }
        connector = Connector.objects.get(owner=app_user)
        assert connector.version_number == 2

    def test_name_is_unique_per_owner(self, app_user, other_user):
        connect(app_user)
        connect(app_user, OAuthService.MICROSOFT)
        connect(other_user)
        res = login(app_user).patch(f"{PERSONAL}google/", {"name": "OneDrive・SharePoint"}, format="json")
        assert res.status_code == 400
        res = login(other_user).patch(f"{PERSONAL}google/", {"name": "OneDrive・SharePoint"}, format="json")
        assert res.status_code == 200

    def test_cannot_edit_without_connector(self, app_user, other_user):
        connect(other_user)
        assert login(app_user).patch(f"{PERSONAL}google/", {"name": "x"}, format="json").status_code == 404

    def test_disconnect_google_revokes(self, app_user, provider):
        connect(app_user)
        assert login(app_user).post(f"{PERSONAL}google/disconnect/").status_code == 204
        assert str(provider.requests[0].url) == "https://oauth2.googleapis.com/revoke"
        assert provider.forms()[0] == {"token": "refresh-1"}
        assert not UserOAuthToken.objects.exists()
        connector = Connector.objects.get(owner=app_user)
        assert not connector.in_service()
        (entry,) = login(app_user).get(PERSONAL).data
        assert entry["status"] is None and entry["connector"]["id"] == connector.uid

    def test_disconnect_continues_when_revoke_fails(self, app_user, provider):
        connect(app_user)
        provider.responses.append((500, {}))
        assert login(app_user).post(f"{PERSONAL}google/disconnect/").status_code == 204
        assert not UserOAuthToken.objects.exists()

    def test_disconnect_microsoft_only_forgets(self, app_user, provider):
        connect(app_user, OAuthService.MICROSOFT)
        assert login(app_user).post(f"{PERSONAL}microsoft/disconnect/").status_code == 204
        assert not provider.requests
        assert not UserOAuthToken.objects.exists()

    def test_tokens_are_not_returned(self, app_user):
        connect(app_user)
        body = json.dumps(login(app_user).get(PERSONAL).data)
        assert "access-1" not in body and "refresh-1" not in body


@pytest.mark.django_db
class TestInService:
    def test_rules(self, app_user):
        token = connect(app_user)
        connector = Connector.objects.get(owner=app_user)

        def check(expected: bool):
            fresh = Connector.objects.get(pk=connector.pk)
            assert fresh.in_service() is expected
            assert Connector.objects.in_service().filter(pk=connector.pk).exists() is expected

        check(True)
        token.status = OAuthTokenStatus.REAUTH_REQUIRED
        token.save()
        check(False)
        token.status = OAuthTokenStatus.ACTIVE
        token.save()
        OAuthApp.objects.update(is_active=False)
        check(False)
        OAuthApp.objects.update(is_active=True)
        app_user.is_active = False
        app_user.save()
        check(False)

    def test_used_only_by_the_owner_in_conversations(self, app_user, other_user):
        """本人の会話でだけ使う。タスク・Skillの判定（`personal` なし）には含めない（design.md §4.9.7）"""
        connect(app_user)
        connector = Connector.objects.get(owner=app_user)
        assert connector.can(app_user, ConnectorAction.USE, personal=True)
        assert not connector.can(app_user, ConnectorAction.USE)
        assert not connector.can(other_user, ConnectorAction.USE, personal=True)
        assert Connector.objects.usable_by(app_user, personal=True).filter(pk=connector.pk).exists()
        assert not Connector.objects.usable_by(app_user).filter(pk=connector.pk).exists()
        assert not Connector.objects.usable_by(other_user, personal=True).filter(pk=connector.pk).exists()
        [listed] = login(app_user).get("/api/app/v1/connectors/").data["results"]
        assert (listed["id"], listed["scope"], listed["extension_name"]) == (connector.uid, 1, "Google Drive")
        assert login(other_user).get("/api/app/v1/connectors/").data["results"] == []

    def test_not_in_manage(self, app_user, platform_admin):
        """個人のものは本人だけが見る。管理画面には出さない"""
        ConnectorFactory.create()
        connect(app_user)
        personal = Connector.objects.get(owner=app_user)
        client = login(platform_admin)
        names = [c["name"] for c in client.get("/api/v1/connectors/").data["results"]]
        assert personal.name not in names and len(names) == 1
        assert client.get(f"/api/v1/connectors/{personal.uid}/").status_code == 404
        assert client.get(f"/api/v1/connectors/{personal.uid}/versions/").status_code == 404


@pytest.mark.django_db
class TestAccessToken:
    def test_fresh(self, app_user, provider):
        token = connect(app_user)
        assert oauth.access_token(token) == "access-1"
        assert not provider.requests

    def test_refresh_and_rotation(self, app_user, provider):
        token = connect(app_user, OAuthService.MICROSOFT, expires=timezone.now() + timedelta(seconds=30))
        provider.responses.append((200, {"access_token": "access-2", "refresh_token": "refresh-2", "expires_in": 3600}))
        assert oauth.access_token(token) == "access-2"
        form = provider.forms()[0]
        assert form["grant_type"] == "refresh_token"
        assert form["refresh_token"] == "refresh-1"
        assert "Files.Read.All" in form["scope"]
        token.refresh_from_db()
        assert token.refresh_token.reveal() == "refresh-2"
        assert token.expires is not None and token.expires > timezone.now() + timedelta(minutes=50)

    def test_keeps_refresh_token_when_not_rotated(self, app_user, provider):
        token = connect(app_user, expires=None)
        provider.responses.append((200, {"access_token": "access-2", "expires_in": 3600}))
        assert oauth.access_token(token) == "access-2"
        token.refresh_from_db()
        assert token.refresh_token.reveal() == "refresh-1"

    def test_revoked(self, app_user, provider):
        token = connect(app_user, expires=None)
        provider.responses.append((400, {"error": "invalid_grant"}))
        with pytest.raises(oauth.OAuthError) as exc:
            oauth.access_token(token)
        assert exc.value.code == "reauth"
        token.refresh_from_db()
        assert token.status == OAuthTokenStatus.REAUTH_REQUIRED
        assert not token.access_token
        assert not Connector.objects.get(owner=app_user).in_service()

    def test_transient_failure_keeps_the_token(self, app_user, provider):
        token = connect(app_user, expires=None)
        provider.responses.append((503, {}))
        with pytest.raises(oauth.OAuthError) as exc:
            oauth.access_token(token)
        assert exc.value.code == "exchange"
        token.refresh_from_db()
        assert token.status == OAuthTokenStatus.ACTIVE

    def test_app_disabled(self, app_user, provider):
        token = connect(app_user, expires=None)
        OAuthApp.objects.update(is_active=False)
        with pytest.raises(oauth.OAuthError):
            oauth.access_token(token)
        assert not provider.requests

    @pytest.mark.django_db(transaction=True)
    def test_waits_for_a_concurrent_refresh(self, provider):
        """別のプロセスが更新している間は、その確定を待ち、更新されたaccess tokenを使う（refresh tokenを2度使わない）"""
        user = UserFactory.create()
        token = connect(user, expires=None)
        locked = threading.Event()
        errors: list[BaseException] = []

        def other_worker():
            try:
                with transaction.atomic():
                    row = UserOAuthToken.objects.select_for_update().get(pk=token.pk)
                    locked.set()
                    wait_for_lock_waiter()
                    row.access_token = "access-other"
                    row.expires = timezone.now() + timedelta(hours=1)
                    row.save()
            except BaseException as exc:
                errors.append(exc)
            finally:
                connection.close()

        thread = threading.Thread(target=other_worker)
        thread.start()
        assert locked.wait(timeout=5)
        assert oauth.access_token(token) == "access-other"
        thread.join()
        assert not errors
        assert not provider.requests
