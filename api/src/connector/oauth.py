"""個人のConnectorのOAuth（design.md §4.9.7）。

本人が業務画面で「接続」すると、`authorization_url()` で同意の画面のURLを作り（PKCEと `state` をセッションに置く）、
プロバイダから戻ったコールバックで `complete()` がcodeをtokenに替えて保存し、個人のConnectorを作る。
接続できるのは自社のアカウントだけ：Microsoftはテナントを固定してIDトークンの `tid` を確かめ、Googleは `hd` を
確かめ、どちらもメールアドレスが連携先で許可したドメインにあることを確かめる。

IDトークンは、client secretで認証したtokenの要求の応答としてTLSで直接受け取るので、署名は確かめない
（OpenID Connect Core 1.0 §3.1.3.7）。

tokenはControl Planeの中だけで使い、Runner・Sandbox・ログ・画面へ出さない。access tokenの更新は、tokenの行ロックを
取ってから1つのプロセスだけが行う（`access_token()`。Microsoft等はrefresh tokenを使うたびに新しいものに替えるため）。
"""

import base64
import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, ClassVar
from urllib.parse import urlencode

import httpx
from django.db import transaction
from django.http import HttpRequest
from django.urls import reverse
from django.utils import timezone

from .models import (
    VERSION_FIELDS,
    Connector,
    ConnectorScope,
    OAuthApp,
    OAuthService,
    OAuthTokenStatus,
    UserOAuthToken,
)

logger = logging.getLogger(__name__)

# 同意の画面へ送ってから戻るまでの上限（秒）。過ぎた `state` は受け付けない
STATE_MAX_AGE = 10 * 60
# セッションに置く、戻りを待つ接続の数の上限（複数のタブで始めたときのため。古いものから捨てる）
MAX_PENDING = 5
SESSION_KEY = "connector_oauth"
# プロバイダへの要求のタイムアウト（秒）
TIMEOUT = 15
# access tokenの期限のこれだけ前に更新する（秒）
REFRESH_MARGIN = 120

GRAPH = "https://graph.microsoft.com/"


@dataclass(frozen=True)
class Provider:
    """サービスごとのOAuthの決まり"""

    scopes: tuple[str, ...]
    # 同意で外されると使えないscope（Googleは同意の画面でscopeごとに外せる）
    required: tuple[str, ...]

    def authorize_endpoint(self, app: OAuthApp) -> str:
        raise NotImplementedError

    def token_endpoint(self, app: OAuthApp) -> str:
        raise NotImplementedError

    def extra_params(self, app: OAuthApp) -> dict[str, str]:
        return {}

    def refresh_params(self) -> dict[str, str]:
        return {}

    def granted(self, scope: str) -> set[str]:
        return set(scope.split())

    def account_error(self, app: OAuthApp, claims: dict[str, Any]) -> str | None:
        """自社のアカウントでなければ理由（ログに残す）"""
        raise NotImplementedError

    def account_email(self, claims: dict[str, Any]) -> str:
        return str(claims.get("email") or "").strip().lower()


class GoogleProvider(Provider):
    def authorize_endpoint(self, app: OAuthApp) -> str:
        return "https://accounts.google.com/o/oauth2/v2/auth"

    def token_endpoint(self, app: OAuthApp) -> str:
        return "https://oauth2.googleapis.com/token"

    def extra_params(self, app: OAuthApp) -> dict[str, str]:
        # refresh tokenは同意のたびに得られるとは限らないので、毎回同意させて必ず得る
        return {"access_type": "offline", "prompt": "consent", "hd": app.hosted_domain}

    def account_error(self, app: OAuthApp, claims: dict[str, Any]) -> str | None:
        if claims.get("hd") != app.hosted_domain:
            return f"hd={claims.get('hd')!r}"
        if claims.get("email_verified") is not True:
            return "email_not_verified"
        return None


class MicrosoftProvider(Provider):
    def _base(self, app: OAuthApp) -> str:
        return f"https://login.microsoftonline.com/{app.tenant_id}/oauth2/v2.0"

    def authorize_endpoint(self, app: OAuthApp) -> str:
        return f"{self._base(app)}/authorize"

    def token_endpoint(self, app: OAuthApp) -> str:
        return f"{self._base(app)}/token"

    def extra_params(self, app: OAuthApp) -> dict[str, str]:
        return {"prompt": "select_account"}

    def refresh_params(self) -> dict[str, str]:
        return {"scope": " ".join(self.scopes)}

    def granted(self, scope: str) -> set[str]:
        # Graphのscopeは、応答ではURLの前置きを付けたり付けなかったりする
        return {s.removeprefix(GRAPH) for s in scope.split()}

    def account_error(self, app: OAuthApp, claims: dict[str, Any]) -> str | None:
        if claims.get("tid") != app.tenant_id:
            return f"tid={claims.get('tid')!r}"
        return None

    def account_email(self, claims: dict[str, Any]) -> str:
        # emailはテナントの設定によっては入らない。preferred_usernameは通常UPN（メールアドレスの形）
        return str(claims.get("email") or claims.get("preferred_username") or "").strip().lower()


PROVIDERS: dict[str, Provider] = {
    OAuthService.GOOGLE: GoogleProvider(
        scopes=("openid", "email", "https://www.googleapis.com/auth/drive.readonly"),
        required=("https://www.googleapis.com/auth/drive.readonly",),
    ),
    OAuthService.MICROSOFT: MicrosoftProvider(
        scopes=(
            "openid",
            "email",
            "offline_access",
            "User.Read",
            f"{GRAPH}Files.Read.All",
            f"{GRAPH}Sites.Read.All",
        ),
        required=("Files.Read.All", "Sites.Read.All"),
    ),
}

# 接続したときに作る個人のConnectorの名前と説明（本人が変えられる）
DEFAULT_NAMES = {OAuthService.GOOGLE: "Google Drive", OAuthService.MICROSOFT: "OneDrive・SharePoint"}
DEFAULT_DESCRIPTIONS = {
    OAuthService.GOOGLE: "自分のGoogle Driveのファイル（共有されたものを含む）",
    OAuthService.MICROSOFT: "自分のOneDriveとSharePointのファイル（共有されたものを含む）",
}


class OAuthError(Exception):
    """接続・更新の失敗。`code` は画面へ返す理由（コールバックではURLの `oauth_error` に入れる）"""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class OAuthClient:
    """プロバイダへのHTTPの要求。テストでは `transport` を差し替える"""

    transport: ClassVar[httpx.BaseTransport | None] = None
    # 同意の画面のURLをサービスごとに差し替える（確認用の偽の連携先。devtools/fake_oauth.py）
    authorize_endpoints: ClassVar[dict[str, str]] = {}

    @classmethod
    def post(cls, url: str, data: dict[str, str]) -> httpx.Response:
        with httpx.Client(timeout=TIMEOUT, trust_env=False, transport=cls.transport) as client:
            return client.post(url, data=data, headers={"Accept": "application/json"})


def callback_url(request: HttpRequest) -> str:
    """プロバイダのアプリの登録に、リダイレクトURIとして登録するURL（両方のサービスで同じ）"""
    return request.build_absolute_uri(reverse("connector_oauth_callback"))


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorization_url(request: HttpRequest, app: OAuthApp) -> str:
    """同意の画面のURL。`state` とPKCEのverifierはセッションに置き、コールバックで確かめる"""
    provider = PROVIDERS[app.service]
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    now = time.time()
    pending = {
        key: value
        for key, value in request.session.get(SESSION_KEY, {}).items()
        if now - value.get("at", 0) < STATE_MAX_AGE
    }
    pending[state] = {"verifier": verifier, "service": app.service, "app": app.uid, "at": now}
    request.session[SESSION_KEY] = dict(sorted(pending.items(), key=lambda kv: kv[1]["at"])[-MAX_PENDING:])
    params = {
        "client_id": app.client_id,
        "response_type": "code",
        "redirect_uri": callback_url(request),
        "scope": " ".join(provider.scopes),
        "state": state,
        "code_challenge": _pkce_challenge(verifier),
        "code_challenge_method": "S256",
        **provider.extra_params(app),
    }
    endpoint = OAuthClient.authorize_endpoints.get(app.service) or provider.authorize_endpoint(app)
    return f"{endpoint}?{urlencode(params)}"


def _pop_pending(request: HttpRequest, state: str) -> dict[str, Any]:
    pending = dict(request.session.get(SESSION_KEY, {}))
    entry = pending.pop(state, None) if state else None
    request.session[SESSION_KEY] = pending
    if entry is None or time.time() - entry.get("at", 0) >= STATE_MAX_AGE:
        raise OAuthError("state")
    return entry


def _id_claims(id_token: str) -> dict[str, Any]:
    try:
        payload = id_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError) as exc:
        raise OAuthError("exchange", "id_token") from exc
    if not isinstance(claims, dict):
        raise OAuthError("exchange", "id_token")
    return claims


def _token_request(app: OAuthApp, data: dict[str, str]) -> dict[str, Any]:
    """tokenの要求。`invalid_grant`（codeやrefresh tokenが使えない）は `invalid_grant`、ほかの失敗は `exchange`"""
    provider = PROVIDERS[app.service]
    body = {"client_id": app.client_id, "client_secret": app.client_secret.reveal(), **data}
    try:
        response = OAuthClient.post(provider.token_endpoint(app), body)
    except httpx.HTTPError as exc:
        raise OAuthError("exchange", type(exc).__name__) from exc
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    if response.status_code != 200:
        error = str(payload.get("error") or response.status_code)
        raise OAuthError("invalid_grant" if error == "invalid_grant" else "exchange", error)
    if not payload.get("access_token"):
        raise OAuthError("exchange", "no_access_token")
    return payload


def _expires(payload: dict[str, Any]):
    try:
        seconds = int(payload.get("expires_in") or 0)
    except (TypeError, ValueError):
        seconds = 0
    return timezone.now() + timedelta(seconds=seconds) if seconds > 0 else None


def complete(request: HttpRequest, *, state: str, code: str, error: str = "") -> UserOAuthToken:
    """コールバックの処理。codeをtokenに替え、自社のアカウントで必要なscopeがあることを確かめて保存する"""
    entry = _pop_pending(request, state)
    if error:
        # 本人が同意しなかった（access_denied）等
        raise OAuthError("denied", error)
    if not code:
        raise OAuthError("exchange", "no_code")
    app = OAuthApp.objects.active().filter(uid=entry["app"], service=entry["service"]).first()
    if app is None:
        raise OAuthError("unavailable")
    provider = PROVIDERS[app.service]
    payload = _token_request(
        app,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": callback_url(request),
            "code_verifier": entry["verifier"],
        },
    )
    claims = _id_claims(str(payload.get("id_token") or ""))
    email = provider.account_email(claims)
    if (reason := provider.account_error(app, claims)) or not app.allows_email(email):
        logger.warning("個人Connectorの接続を断った: service=%s reason=%s email=%s", app.service, reason, email)
        raise OAuthError("account")
    granted = provider.granted(str(payload.get("scope") or ""))
    if missing := [s for s in provider.required if s not in granted]:
        raise OAuthError("scope", " ".join(missing))
    refresh = str(payload.get("refresh_token") or "")
    if not refresh:
        raise OAuthError("exchange", "no_refresh_token")
    return save_connection(
        request.user,
        app,
        account_email=email,
        scopes=sorted(granted),
        access_token=str(payload["access_token"]),
        refresh_token=refresh,
        expires=_expires(payload),
    )


@transaction.atomic
def save_connection(user, app: OAuthApp, **token_fields: Any) -> UserOAuthToken:
    """tokenを保存し、本人のそのサービスの個人のConnectorがなければ作る（再接続では同じものに戻る）"""
    token, _ = UserOAuthToken.objects.select_for_update().update_or_create(
        user=user,
        service=app.service,
        defaults={"app": app, "status": OAuthTokenStatus.ACTIVE, **token_fields},
    )
    exists = Connector.objects.filter(
        scope=ConnectorScope.PERSONAL, owner=user, service=app.service, deleted=False
    ).exists()
    if not exists:
        Connector.create_with_version(
            actor=user,
            name=_free_name(user, DEFAULT_NAMES[OAuthService(app.service)]),
            scope=ConnectorScope.PERSONAL,
            owner=user,
            service=app.service,
            content=personal_version(description=DEFAULT_DESCRIPTIONS[OAuthService(app.service)]),
        )
    return token


def personal_version(**fields: Any) -> dict[str, Any]:
    """個人のConnectorの版の項目。境界（表・上限・機密のフラグ）は持たないので既定の値にする"""
    content: dict[str, Any] = {
        "description": "",
        "default_schema": "",
        "tables": [],
        "max_rows": 1000,
        "max_result_bytes": 10 * 1024 * 1024,
        "timeout_seconds": 30,
        "is_sensitive": False,
    }
    content.update(fields)
    assert set(content) == set(VERSION_FIELDS)
    return content


def _free_name(user, name: str) -> str:
    """本人の個人のConnectorと重ならない名前（本人が別のものをこの名前に変えていたとき）"""
    taken = set(
        Connector.objects.filter(scope=ConnectorScope.PERSONAL, owner=user, deleted=False).values_list(
            "name", flat=True
        )
    )
    candidate, n = name, 2
    while candidate in taken:
        candidate, n = f"{name} {n}", n + 1
    return candidate


def access_token(token: UserOAuthToken) -> str:
    """使えるaccess token。期限が近ければ、tokenの行ロックを取って1つのプロセスだけが更新する。

    refresh tokenが失効していたら「再接続が必要」にして `OAuthError("reauth")`。プロバイダに届かない等の一時的な
    失敗は `OAuthError("exchange")`（状態は変えない）
    """
    if _fresh(token):
        return token.access_token.reveal()
    with transaction.atomic():
        locked = UserOAuthToken.objects.select_for_update().select_related("app").get(pk=token.pk)
        if locked.status != OAuthTokenStatus.ACTIVE or not locked.app.in_service():
            raise OAuthError("reauth")
        if not _fresh(locked):
            _refresh(locked)
    token.refresh_from_db()
    if token.status != OAuthTokenStatus.ACTIVE:
        raise OAuthError("reauth")
    return token.access_token.reveal()


def _fresh(token: UserOAuthToken) -> bool:
    return (
        token.status == OAuthTokenStatus.ACTIVE
        and bool(token.access_token)
        and token.expires is not None
        and token.expires > timezone.now() + timedelta(seconds=REFRESH_MARGIN)
    )


def _refresh(token: UserOAuthToken) -> None:
    """行ロックの中で呼ぶ。失効していたら状態を変えて保存する（呼び出し元のtransactionで確定する）"""
    provider = PROVIDERS[token.service]
    try:
        payload = _token_request(
            token.app,
            {"grant_type": "refresh_token", "refresh_token": token.refresh_token.reveal(), **provider.refresh_params()},
        )
    except OAuthError as exc:
        if exc.code != "invalid_grant":
            raise
        token.status = OAuthTokenStatus.REAUTH_REQUIRED
        token.access_token = ""
        token.expires = None
        token.save(update_fields=["status", "access_token", "expires", "updated"])
        return
    token.access_token = str(payload["access_token"])
    token.expires = _expires(payload)
    fields = ["access_token", "expires", "updated"]
    if new_refresh := payload.get("refresh_token"):
        token.refresh_token = str(new_refresh)
        fields.append("refresh_token")
    token.save(update_fields=fields)


def disconnect(token: UserOAuthToken) -> None:
    """切断する。プロバイダで失効させ（失敗しても続ける）、tokenを消す。個人のConnectorは残し、再接続で戻る"""
    if token.service == OAuthService.GOOGLE and token.refresh_token:
        try:
            # refresh tokenを失効させると、それから得たaccess tokenも使えなくなる
            response = OAuthClient.post("https://oauth2.googleapis.com/revoke", {"token": token.refresh_token.reveal()})
            if response.status_code != 200:
                logger.warning("Googleのtokenの失効に失敗した: status=%s", response.status_code)
        except httpx.HTTPError as exc:
            logger.warning("Googleのtokenの失効に失敗した: %s", type(exc).__name__)
    # Microsoftには、アプリごとにrefresh tokenを失効させる口がない（サインインのセッション全体を失効させる操作しか
    # ない）ので、Yorikiの保存を消すだけにする
    token.delete()
