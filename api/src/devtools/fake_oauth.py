"""確認用の偽の連携先（Google）。個人Connectorの接続から会話での利用までを、本物のGoogleなしで流す（E2E。
docs/development.md §6.3）。

`YORIKI_DEV_FAKE_OAUTH=true`（DEBUG のときだけ効く）で、apiとqclusterの起動時（`DevtoolsConfig.ready`）に
次を差し替える。

- 同意の画面：Googleの代わりに、Yorikiの中の確認用のページ（`authorize`）へ移る。ログインしている本人のアカウントで
  「許可」か「拒否」を選び、コールバックへ戻る
- tokenの要求・失効とDrive APIの要求：`OAuthClient.transport`・`FilesHTTP.transport` を偽のtransportにする。Google以外の
  ホストへの要求は、そのまま送る

Driveには決まったファイル（`FILES`）だけがある。
"""

import base64
import json
import logging
import re
import secrets
from typing import Any
from urllib.parse import urlencode

import httpx
from django.conf import settings
from django.core import signing
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.utils.html import format_html

from connector import oauth
from connector.files.base import FilesHTTP
from connector.models import OAuthService

logger = logging.getLogger(__name__)

AUTHORIZE_PATH = "/api/dev/fake_oauth/authorize/"
SALT = "devtools.fake_oauth"
# 偽のaccess tokenの前置き。Drive APIはこれで始まるtokenだけを受け付ける
ACCESS_PREFIX = "fake-access-"

TOKEN_HOST = "oauth2.googleapis.com"
DRIVE_HOST = "www.googleapis.com"
DRIVE_PATH = "/drive/v3"
FOLDER = "application/vnd.google-apps.folder"

FOLDER_ID = "seed-dev-folder"
VENDORS_ID = "seed-dev-vendors"
MODIFIED = "2026-12-01T09:00:00.000Z"
VENDORS_CSV = "コード,取引先名,担当\nG001,北の森商店,佐藤\nG002,南風物流,鈴木\n".encode()

# 偽のDriveのファイル。`content` のないものはフォルダ
FILES: list[dict[str, Any]] = [
    {"id": FOLDER_ID, "name": "確認用のフォルダ（seed_dev）", "mimeType": FOLDER, "parents": ["root"]},
    {
        "id": VENDORS_ID,
        "name": "取引先の一覧（seed_dev）.csv",
        "mimeType": "text/csv",
        "parents": [FOLDER_ID],
        "content": VENDORS_CSV,
    },
]


def install() -> None:
    """同意の画面とGoogleへの要求を偽のものに差し替える（起動時に1回）"""
    transport = FakeGoogleTransport()
    oauth.OAuthClient.transport = transport
    oauth.OAuthClient.authorize_endpoints[OAuthService.GOOGLE] = AUTHORIZE_PATH
    FilesHTTP.transport = transport
    logger.warning("個人Connectorの連携先（Google）を確認用の偽のものにしました（YORIKI_DEV_FAKE_OAUTH）")


def authorize(request: HttpRequest) -> HttpResponse:
    """偽の同意の画面。ログインしている本人のアカウントで「許可」か「拒否」を選ぶ"""
    user = request.user
    if not user.is_authenticated:
        return HttpResponseRedirect(settings.LOGIN_URL)
    redirect_uri = request.GET.get("redirect_uri", "")
    state = request.GET.get("state", "")
    # 開いたリダイレクトにしない（戻る先はYorikiのコールバックだけ）
    if redirect_uri != oauth.callback_url(request) or not state:
        return HttpResponseBadRequest("redirect_uri と state を確かめてください")
    code = signing.dumps({"email": user.email, "nonce": secrets.token_urlsafe(8)}, salt=SALT)
    allow = f"{redirect_uri}?{urlencode({'code': code, 'state': state})}"
    deny = f"{redirect_uri}?{urlencode({'error': 'access_denied', 'state': state})}"
    body = format_html(
        '<!doctype html><html lang="ja"><head><meta charset="utf-8"><title>確認用の同意の画面</title></head>'
        "<body><h1>確認用の同意の画面（偽のGoogle）</h1>"
        "<p>アカウント：{}</p><p>求めている権限：{}</p>"
        '<p><a href="{}">許可</a> <a href="{}">拒否</a></p></body></html>',
        user.email,
        request.GET.get("scope", ""),
        allow,
        deny,
    )
    return HttpResponse(body)


class FakeGoogleTransport(httpx.BaseTransport):
    """GoogleのtokenとDrive APIの偽物。ほかのホストへの要求は本物のtransportで送る"""

    def __init__(self) -> None:
        self._real = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == TOKEN_HOST:
            return _token(request)
        if host == DRIVE_HOST and request.url.path.startswith(DRIVE_PATH):
            return _drive(request)
        return self._real.handle_request(request)

    def close(self) -> None:
        self._real.close()


def _unsigned_jwt(claims: dict[str, Any]) -> str:
    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}."


def _token(request: httpx.Request) -> httpx.Response:
    request.read()
    form = dict(httpx.QueryParams(request.content.decode()))
    if request.url.path == "/revoke":
        return httpx.Response(200, json={})
    if request.url.path != "/token":
        return httpx.Response(404, json={"error": "not_found"})
    access = {"access_token": ACCESS_PREFIX + secrets.token_urlsafe(16), "expires_in": 3600, "token_type": "Bearer"}
    if form.get("grant_type") == "refresh_token":
        return httpx.Response(200, json=access)
    try:
        email = signing.loads(form.get("code", ""), salt=SALT, max_age=oauth.STATE_MAX_AGE)["email"]
    except signing.BadSignature:
        return httpx.Response(400, json={"error": "invalid_grant"})
    provider = oauth.PROVIDERS[OAuthService.GOOGLE]
    claims = {"email": email, "email_verified": True, "hd": email.rpartition("@")[2]}
    return httpx.Response(
        200,
        json={
            **access,
            "refresh_token": "fake-refresh-" + secrets.token_urlsafe(16),
            "scope": " ".join(provider.scopes),
            "id_token": _unsigned_jwt(claims),
        },
    )


def _metadata(item: dict[str, Any]) -> dict[str, Any]:
    meta = {k: v for k, v in item.items() if k not in ("content", "parents")}
    meta.update({"modifiedTime": MODIFIED, "version": "1", "webViewLink": f"https://drive.example/{item['id']}"})
    if "content" in item:
        meta["size"] = str(len(item["content"]))
    return meta


def _matches(item: dict[str, Any], q: str) -> bool:
    """検索・一覧の条件（`q`）のうち、親（`'id' in parents`）と語（`fullText contains '語'`）だけを見る"""
    if (parent := re.search(r"'([^']*)' in parents", q)) and parent.group(1) not in item["parents"]:
        return False
    if word := re.search(r"fullText contains '((?:[^'\\]|\\.)*)'", q):
        text = word.group(1).replace("\\'", "'").replace("\\\\", "\\")
        if text not in item["name"] and text not in item.get("content", b"").decode():
            return False
    return True


def _drive(request: httpx.Request) -> httpx.Response:
    if not request.headers.get("Authorization", "").startswith(f"Bearer {ACCESS_PREFIX}"):
        return httpx.Response(401, json={"error": {"message": "Invalid Credentials"}})
    path = request.url.path.removeprefix(DRIVE_PATH)
    params = request.url.params
    if path == "/drives":
        return httpx.Response(200, json={"drives": []})
    if path == "/files":
        q = params.get("q", "")
        return httpx.Response(200, json={"files": [_metadata(f) for f in FILES if _matches(f, q)]})
    file_id = path.removeprefix("/files/")
    item = next((f for f in FILES if f["id"] == file_id), None)
    if item is None:
        return httpx.Response(404, json={"error": {"message": "File not found"}})
    if params.get("alt") == "media" and "content" in item:
        return httpx.Response(200, content=item["content"], headers={"Content-Type": item["mimeType"]})
    return httpx.Response(200, json=_metadata(item))
