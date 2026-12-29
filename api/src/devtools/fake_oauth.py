"""確認用の偽の連携先（Google・Microsoft）。個人Connectorの接続から会話での利用までを、本物のサービスなしで流す（E2E。
docs/development.md §6.3）。

`YORIKI_DEV_FAKE_OAUTH=true`（DEBUG のときだけ効く）で、apiとqclusterの起動時（`DevtoolsConfig.ready`）に
次を差し替える。

- 同意の画面：サービスの代わりに、Yorikiの中の確認用のページ（`authorize`）へ移る。ログインしている本人のアカウントで
  「許可」か「拒否」を選び、コールバックへ戻る
- tokenの要求・失効とDrive API・Microsoft Graphの要求：`OAuthClient.transport`・`FilesHTTP.transport` を偽のtransport
  にする。ほかのホストへの要求は、そのまま送る

どちらにも決まったファイル（`FILES`・`DRIVE_ITEMS`）だけがある。
"""

import base64
import json
import logging
import re
import secrets
from collections.abc import Callable
from typing import Any
from urllib.parse import unquote, urlencode

import httpx
from django.conf import settings
from django.core import signing
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBadRequest, HttpResponseRedirect
from django.utils.html import format_html

from connector import oauth
from connector.files.base import FilesHTTP
from connector.models import OAuthService

logger = logging.getLogger(__name__)

# 偽の同意の画面のパス（devtools/urls.py と同じ）
AUTHORIZE_PATHS = {service: f"/api/dev/fake_oauth/{service}/authorize/" for service in OAuthService.values}
LABELS = {OAuthService.GOOGLE: "Google", OAuthService.MICROSOFT: "Microsoft"}
SALT = "devtools.fake_oauth"

# --- Google ---
GOOGLE_TOKEN_HOST = "oauth2.googleapis.com"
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

# --- Microsoft ---
MICROSOFT_TOKEN_HOST = "login.microsoftonline.com"
GRAPH_HOST = "graph.microsoft.com"
GRAPH_PATH = "/v1.0"
# 中身の取得のリダイレクト先（本物では署名済みの短命のURL）
CONTENT_HOST = "seed-dev.sharepoint.example"

ONEDRIVE_ID = "b!seed-dev-onedrive"
LIBRARY_ID = "b!seed-dev-library"
SITE_ID = "seed-dev.sharepoint.example,5eed0001-0000-4000-8000-000000000001,5eed0001-0000-4000-8000-000000000002"
MEMO_FOLDER_ID = "01SEEDDEVFOLDER"
MEMO_ID = "01SEEDDEVMEMO"
BRANCHES_ID = "01SEEDDEVBRANCHES"
BRANCHES_CSV = "コード,取引先名,支店\nM001,東町工務店,横浜\nM002,西川製作所,神戸\n".encode()

# 偽のOneDrive（本人のドライブ）と、SharePointのサイトのドキュメントライブラリのアイテム。`parent` が空なら
# ドライブの直下、`content` のないものはフォルダ
DRIVE_ITEMS: list[dict[str, Any]] = [
    {"drive": ONEDRIVE_ID, "id": MEMO_FOLDER_ID, "parent": "", "name": "確認用のフォルダ（seed_dev）"},
    {
        "drive": ONEDRIVE_ID,
        "id": MEMO_ID,
        "parent": MEMO_FOLDER_ID,
        "name": "メモ（seed_dev）.txt",
        "mime": "text/plain",
        "content": "OneDriveの確認用のメモ\n".encode(),
    },
    {
        "drive": LIBRARY_ID,
        "id": BRANCHES_ID,
        "parent": "",
        "name": "取引先の支店（seed_dev）.csv",
        "mime": "text/csv",
        "content": BRANCHES_CSV,
    },
]


def install() -> None:
    """同意の画面とサービスへの要求を偽のものに差し替える（起動時に1回）"""
    transport = FakeServiceTransport()
    oauth.OAuthClient.transport = transport
    oauth.OAuthClient.authorize_endpoints.update(AUTHORIZE_PATHS)
    FilesHTTP.transport = transport
    logger.warning("個人Connectorの連携先を確認用の偽のものにしました（YORIKI_DEV_FAKE_OAUTH）")


def authorize(request: HttpRequest, service: str) -> HttpResponse:
    """偽の同意の画面。ログインしている本人のアカウントで「許可」か「拒否」を選ぶ"""
    user = request.user
    if not user.is_authenticated:
        return HttpResponseRedirect(settings.LOGIN_URL)
    if service not in OAuthService.values:
        raise Http404
    redirect_uri = request.GET.get("redirect_uri", "")
    state = request.GET.get("state", "")
    # 開いたリダイレクトにしない（戻る先はYorikiのコールバックだけ）
    if redirect_uri != oauth.callback_url(request) or not state:
        return HttpResponseBadRequest("redirect_uri と state を確かめてください")
    code = signing.dumps({"service": service, "email": user.email, "nonce": secrets.token_urlsafe(8)}, salt=SALT)
    allow = f"{redirect_uri}?{urlencode({'code': code, 'state': state})}"
    deny = f"{redirect_uri}?{urlencode({'error': 'access_denied', 'state': state})}"
    body = format_html(
        '<!doctype html><html lang="ja"><head><meta charset="utf-8"><title>確認用の同意の画面</title></head>'
        "<body><h1>確認用の同意の画面（偽の{}）</h1>"
        "<p>アカウント：{}</p><p>求めている権限：{}</p>"
        '<p><a href="{}">許可</a> <a href="{}">拒否</a></p></body></html>',
        LABELS[OAuthService(service)],
        user.email,
        request.GET.get("scope", ""),
        allow,
        deny,
    )
    return HttpResponse(body)


class FakeServiceTransport(httpx.BaseTransport):
    """tokenの要求とDrive API・Microsoft Graphの偽物。ほかのホストへの要求は本物のtransportで送る"""

    def __init__(self) -> None:
        self._real = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        fake: Callable[[httpx.Request], httpx.Response] | None = None
        if host == GOOGLE_TOKEN_HOST:
            fake = _google_token
        elif host == MICROSOFT_TOKEN_HOST:
            fake = _microsoft_token
        elif host == DRIVE_HOST and path.startswith(DRIVE_PATH):
            fake = _drive
        elif host == GRAPH_HOST:
            fake = _graph
        elif host == CONTENT_HOST:
            fake = _graph_content
        return fake(request) if fake else self._real.handle_request(request)

    def close(self) -> None:
        self._real.close()


def _unsigned_jwt(claims: dict[str, Any]) -> str:
    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part(claims)}."


def _access_prefix(service: str) -> str:
    """偽のaccess tokenの前置き。ファイルのAPIは、自分のサービスのtokenだけを受け付ける"""
    return f"fake-access-{service}-"


def _authorized(request: httpx.Request, service: str) -> bool:
    return request.headers.get("Authorization", "").startswith(f"Bearer {_access_prefix(service)}")


def _token(request: httpx.Request, service: str, claims: Callable[[str], dict[str, Any]]) -> httpx.Response:
    """codeかrefresh tokenをaccess tokenに替える。`claims` は、メールアドレスからIDトークンの中身を作る"""
    form = dict(httpx.QueryParams(request.read().decode()))
    refresh = f"fake-refresh-{service}-"
    payload = {
        "access_token": _access_prefix(service) + secrets.token_urlsafe(16),
        "expires_in": 3600,
        "token_type": "Bearer",
        "scope": " ".join(oauth.PROVIDERS[service].scopes),
    }
    if form.get("grant_type") == "refresh_token":
        if not form.get("refresh_token", "").startswith(refresh):
            return httpx.Response(400, json={"error": "invalid_grant"})
        if service == OAuthService.MICROSOFT:
            # 本物と同じく、使うたびに新しいrefresh tokenに替わる
            payload["refresh_token"] = refresh + secrets.token_urlsafe(16)
        return httpx.Response(200, json=payload)
    try:
        code = signing.loads(form.get("code", ""), salt=SALT, max_age=oauth.STATE_MAX_AGE)
    except signing.BadSignature:
        code = {}
    if code.get("service") != service:
        return httpx.Response(400, json={"error": "invalid_grant"})
    payload["refresh_token"] = refresh + secrets.token_urlsafe(16)
    payload["id_token"] = _unsigned_jwt(claims(code["email"]))
    return httpx.Response(200, json=payload)


def _google_token(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/revoke":
        return httpx.Response(200, json={})
    if request.url.path != "/token":
        return httpx.Response(404, json={"error": "not_found"})
    return _token(
        request,
        OAuthService.GOOGLE,
        lambda email: {"email": email, "email_verified": True, "hd": email.rpartition("@")[2]},
    )


def _microsoft_token(request: httpx.Request) -> httpx.Response:
    matched = re.fullmatch(r"/([^/]+)/oauth2/v2\.0/token", request.url.path)
    if matched is None:
        return httpx.Response(404, json={"error": "not_found"})
    tenant = matched[1]
    return _token(request, OAuthService.MICROSOFT, lambda email: {"preferred_username": email, "tid": tenant})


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
    if not _authorized(request, OAuthService.GOOGLE):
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


def _drive_item(item: dict[str, Any], *, search: bool = False) -> dict[str, Any]:
    """Graphの `driveItem`。検索の結果には、本物と同じく `file` を入れない"""
    value = {
        "id": item["id"],
        "name": item["name"],
        "lastModifiedDateTime": "2026-12-01T09:00:00Z",
        "cTag": f"c:{item['id']},1",
        "webUrl": f"https://{CONTENT_HOST}/{item['id']}",
        "parentReference": {"driveId": item["drive"]},
    }
    if "content" not in item:
        return {**value, "folder": {"childCount": sum(i["parent"] == item["id"] for i in DRIVE_ITEMS)}}
    value["size"] = len(item["content"])
    return value if search else {**value, "file": {"mimeType": item["mime"]}}


def _graph_search(request: httpx.Request) -> httpx.Response:
    """Microsoft Search API。KQLのうち、`"` で囲んだ語だけを見る（すべての語が名前か本文にある）"""
    query = json.loads(request.read())["requests"][0]
    terms = re.findall(r'"([^"]*)"', query["query"]["queryString"])
    found = [
        item
        for item in DRIVE_ITEMS
        if all(term in item["name"] or term in item.get("content", b"").decode() for term in terms)
    ]
    end = query["from"] + query["size"]
    container = {
        "hits": [{"resource": _drive_item(item, search=True)} for item in found[query["from"] : end]],
        "moreResultsAvailable": len(found) > end,
    }
    return httpx.Response(200, json={"value": [{"hitsContainers": [container]}]})


def _graph_resource(path: str) -> dict[str, Any] | None:
    """GETの応答の本文。ないものは None"""
    if path == "/me/followedSites":
        site = {
            "id": SITE_ID,
            "displayName": "確認用のサイト（seed_dev）",
            "webUrl": f"https://{CONTENT_HOST}/sites/check",
        }
        return {"value": [site]}
    if path == f"/sites/{SITE_ID}/drives":
        return {"value": [{"id": LIBRARY_ID, "name": "ドキュメント"}]}
    path = path.replace("/me/drive/", f"/drives/{ONEDRIVE_ID}/", 1)
    if matched := re.fullmatch(r"/drives/([^/]+)/(?:root|items/([^/]+))/children", path):
        place = (matched[1], matched[2] or "")
        return {"value": [_drive_item(i) for i in DRIVE_ITEMS if (i["drive"], i["parent"]) == place]}
    return next((_drive_item(i) for i in DRIVE_ITEMS if path == f"/drives/{i['drive']}/items/{i['id']}"), None)


def _graph(request: httpx.Request) -> httpx.Response:
    if not _authorized(request, OAuthService.MICROSOFT):
        return httpx.Response(401, json={"error": {"code": "InvalidAuthenticationToken", "message": "Invalid token"}})
    path = unquote(request.url.path).removeprefix(GRAPH_PATH)
    if request.method == "POST" and path == "/search/query":
        return _graph_search(request)
    resource = _graph_resource(path.removesuffix("/content"))
    if resource is None:
        return httpx.Response(404, json={"error": {"code": "itemNotFound", "message": "The item was not found."}})
    if path.endswith("/content"):
        return httpx.Response(302, headers={"Location": f"https://{CONTENT_HOST}/download/{resource['id']}"})
    return httpx.Response(200, json=resource)


def _graph_content(request: httpx.Request) -> httpx.Response:
    """リダイレクト先の中身。tokenを付けて取りに来たら断る（本物でも、ほかのホストへtokenを渡してはいけない）"""
    if "Authorization" in request.headers:
        return httpx.Response(400, json={"error": {"code": "unexpectedToken", "message": "Do not send the token here"}})
    item = next((i for i in DRIVE_ITEMS if request.url.path == f"/download/{i['id']}" and "content" in i), None)
    if item is None:
        return httpx.Response(404)
    return httpx.Response(200, content=item["content"], headers={"Content-Type": item["mime"]})
