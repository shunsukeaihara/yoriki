"""個人のConnectorのファイルの操作：Microsoft（OneDrive・SharePoint。design.md §4.9.7）。
Graphは `httpx.MockTransport` で置き換える"""

import io
import json
from collections.abc import Callable
from typing import Any
from unittest import mock

import httpx
import pytest

from connector.files.base import FilesError, FilesErrorKind, FilesHTTP, FileType
from connector.files.microsoft import MicrosoftFiles, query_string

GRAPH = "graph.microsoft.com"
DOWNLOAD_HOST = "contoso.sharepoint.com"
Handler = Callable[[httpx.Request], httpx.Response]

DRIVE = "b!drive-1"
FILE: dict[str, Any] = {
    "id": "01ITEM",
    "name": "見積書.xlsx",
    "size": 2048,
    "lastModifiedDateTime": "2026-12-01T09:00:00Z",
    "eTag": '"{ETAG},3"',
    "cTag": '"c:{CTAG},4"',
    "webUrl": "https://contoso.sharepoint.com/personal/u/Documents/見積書.xlsx",
    "file": {"mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
    "parentReference": {"driveId": DRIVE, "id": "01ROOT"},
}
FOLDER: dict[str, Any] = {
    "id": "01FOLDER",
    "name": "経理",
    "folder": {"childCount": 2},
    "parentReference": {"driveId": DRIVE},
}


class FakeGraph:
    """Graphの口。`(メソッド, パス)` ごとに決めた応答を返し、受けた要求を記録する"""

    def __init__(self, routes: dict[str, Handler | tuple[int, dict] | bytes]):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.removeprefix("/v1.0")
        key = f"{request.url.host}{path}" if request.url.host != GRAPH else path
        route = self.routes.get(key)
        if route is None:
            return httpx.Response(404, json={"error": {"code": "itemNotFound", "message": "not found"}})
        if callable(route):
            return route(request)
        if isinstance(route, bytes):
            return httpx.Response(200, content=route)
        status, body = route
        return httpx.Response(status, json=body)

    def params(self, index: int = 0) -> dict[str, str]:
        return dict(self.requests[index].url.params)


@pytest.fixture(name="graph")
def fixture_graph():
    def make(routes):
        fake = FakeGraph(routes)
        patcher = mock.patch.object(FilesHTTP, "transport", httpx.MockTransport(fake))
        patcher.start()
        made.append(patcher)
        return fake

    made: list = []
    yield make
    for patcher in made:
        patcher.stop()


def _hits(*resources, more=False):
    hits = [{"hitId": r.get("id"), "rank": i + 1, "resource": r} for i, r in enumerate(resources)]
    return {"value": [{"hitsContainers": [{"hits": hits, "total": 99, "moreResultsAvailable": more}]}]}


# --- 検索 ---


def test_query_string_quotes_words_and_adds_filters():
    assert query_string('取引先 一覧　"AND" OR', file_type=FileType.PDF, modified_after="2026-11-01") == (
        '"取引先" "一覧" "AND" "OR" (filetype:pdf) LastModifiedTime>=2026-11-01'
    )
    assert query_string("経理", file_type=FileType.FOLDER) == '"経理" IsContainer:true'
    assert query_string('a" filetype:exe') == '"a" "filetype:exe"'
    assert query_string(' " ') == ""


def test_search(graph):
    search_hit = {
        "id": "01HIT",
        "name": "議事録.docx",
        "lastModifiedDateTime": "2026-11-20T00:00:00Z",
        "size": 100,
        "webUrl": "https://contoso.sharepoint.com/sites/sales/Shared Documents/議事録.docx",
        "parentReference": {"driveId": "b!site-drive", "siteId": "contoso.sharepoint.com,g1,g2"},
    }
    no_drive = {"id": "01X", "name": "リストのアイテム"}
    fake = graph({"/search/query": (200, _hits(search_hit, no_drive, more=True))})

    listing = MicrosoftFiles("access-1").search("議事録", file_type=FileType.DOCUMENT, page_token="50")

    request = fake.requests[0]
    assert request.method == "POST"
    assert request.headers["Authorization"] == "Bearer access-1"
    body = json.loads(request.content)["requests"][0]
    assert body["entityTypes"] == ["driveItem"]
    assert body["query"]["queryString"].startswith('"議事録" (filetype:docx OR filetype:doc')
    assert (body["from"], body["size"]) == (50, 50)
    (entry,) = listing.entries  # ドライブのないものは除く
    assert entry.id == "b!site-drive/01HIT"
    assert entry.mime_type == entry.kind == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert (entry.size, entry.is_folder, entry.export_as) == (100, False, "")
    assert listing.next_page_token == "52"


def test_search_last_page_and_bad_page_token(graph):
    graph({"/search/query": (200, _hits(FILE))})
    assert MicrosoftFiles("t").search("見積").next_page_token == ""
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles("t").search("見積", page_token="https://example.com/")
    assert exc.value.kind == FilesErrorKind.UNSUPPORTED


def test_search_needs_words_or_filters(graph):
    fake = graph({})
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles("t").search("  ")
    assert exc.value.kind == FilesErrorKind.UNSUPPORTED
    assert fake.requests == []


# --- 一覧 ---


def test_list_top_adds_followed_sites(graph):
    shared = {
        "id": "01LINK",
        "name": "共有された資料",
        "parentReference": {"driveId": DRIVE},
        "remoteItem": {"id": "01REMOTE", "folder": {}, "parentReference": {"driveId": "b!other"}},
    }
    fake = graph(
        {
            "/me/drive/root/children": (
                200,
                {
                    "value": [FOLDER, FILE, shared],
                    "@odata.nextLink": f"https://{GRAPH}/v1.0/me/drive/root/children?$top=50&$skiptoken=TOKEN1",
                },
            ),
            "/me/followedSites": (
                200,
                {"value": [{"id": "contoso.sharepoint.com,g1,g2", "displayName": "営業部", "webUrl": "https://x"}]},
            ),
        }
    )

    listing = MicrosoftFiles("t").list()

    assert fake.params(0)["$top"] == "50"
    assert [(e.id, e.kind, e.is_folder) for e in listing.entries] == [
        ("site:contoso.sharepoint.com,g1,g2", "SharePoint site", True),
        (f"{DRIVE}/01FOLDER", "folder", True),
        (f"{DRIVE}/01ITEM", FILE["file"]["mimeType"], False),
        ("b!other/01REMOTE", "folder", True),
    ]
    assert listing.entries[2].version == '"c:{CTAG},4"'
    assert listing.next_page_token == "TOKEN1"


def test_list_next_page_of_the_top_does_not_add_sites(graph):
    fake = graph({"/me/drive/root/children": (200, {"value": [FILE]})})
    listing = MicrosoftFiles("t").list(page_token="TOKEN1")
    assert fake.params()["$skiptoken"] == "TOKEN1"
    assert len(fake.requests) == 1
    assert listing.next_page_token == ""


def test_list_top_without_onedrive_still_shows_sites(graph):
    graph({"/me/followedSites": (200, {"value": [{"id": "s1", "displayName": "全社"}]})})
    assert [e.id for e in MicrosoftFiles("t").list().entries] == ["site:s1"]


def test_list_a_site_shows_its_libraries(graph):
    fake = graph(
        {"/sites/contoso.sharepoint.com,g1,g2/drives": (200, {"value": [{"id": "b!lib", "name": "ドキュメント"}]})}
    )
    listing = MicrosoftFiles("t").list("site:contoso.sharepoint.com,g1,g2")
    assert [(e.id, e.kind, e.is_folder) for e in listing.entries] == [("b!lib", "document library", True)]
    assert "$top" in fake.params()


def test_list_a_library_and_a_folder(graph):
    child = {"id": "01C", "name": "a.pdf", "file": {"mimeType": "application/pdf"}}  # driveIdのないもの
    fake = graph(
        {
            "/drives/b!lib/root/children": (200, {"value": [child]}),
            f"/drives/{DRIVE}/items/01FOLDER/children": (200, {"value": [FILE]}),
        }
    )
    assert MicrosoftFiles("t").list("b!lib").entries[0].id == "b!lib/01C"
    assert MicrosoftFiles("t").list(f"{DRIVE}/01FOLDER").entries[0].id == f"{DRIVE}/01ITEM"
    assert len(fake.requests) == 2


@pytest.mark.parametrize("folder", ["../me", "b!lib/../x", "b!lib/a?b", "site:a/b", "b!lib/a/b"])
def test_list_refuses_ids_that_are_not_ids(graph, folder):
    fake = graph({})
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles("t").list(folder)
    assert exc.value.kind == FilesErrorKind.NOT_FOUND
    assert fake.requests == []


# --- 取得 ---


def _redirect(request: httpx.Request) -> httpx.Response:
    return httpx.Response(302, headers={"Location": f"https://{DOWNLOAD_HOST}/download?token=signed"})


def test_download_follows_the_redirect_without_the_token(graph):
    fake = graph(
        {
            f"/drives/{DRIVE}/items/01ITEM": (200, FILE),
            f"/drives/{DRIVE}/items/01ITEM/content": _redirect,
            f"{DOWNLOAD_HOST}/download": b"PK xlsx",
        }
    )
    out = io.BytesIO()
    downloaded = MicrosoftFiles("access-1").download(f"{DRIVE}/01ITEM", out)

    assert out.getvalue() == b"PK xlsx"
    assert (downloaded.name, downloaded.size) == ("見積書.xlsx", 7)
    assert downloaded.mime_type == FILE["file"]["mimeType"]
    assert (downloaded.entry.id, downloaded.entry.version) == (f"{DRIVE}/01ITEM", '"c:{CTAG},4"')
    item, content, signed = fake.requests
    assert item.headers["Authorization"] == content.headers["Authorization"] == "Bearer access-1"
    assert "Authorization" not in signed.headers


def test_download_content_without_a_redirect(graph):
    graph({f"/drives/{DRIVE}/items/01ITEM": (200, FILE), f"/drives/{DRIVE}/items/01ITEM/content": b"data"})
    assert MicrosoftFiles("t").download(f"{DRIVE}/01ITEM", io.BytesIO()).size == 4


def test_download_follows_a_remote_item(graph):
    link = {"id": "01LINK", "name": "共有", "remoteItem": {"id": "01ITEM", "parentReference": {"driveId": "b!other"}}}
    remote = {**FILE, "parentReference": {"driveId": "b!other"}}
    graph(
        {
            f"/drives/{DRIVE}/items/01LINK": (200, link),
            "/drives/b!other/items/01ITEM": (200, remote),
            "/drives/b!other/items/01ITEM/content": b"x",
        }
    )
    assert MicrosoftFiles("t").download(f"{DRIVE}/01LINK", io.BytesIO()).entry.id == "b!other/01ITEM"


@pytest.mark.parametrize(
    "item",
    [FOLDER, {"id": "01NB", "name": "ノート", "package": {"type": "oneNote"}, "parentReference": {"driveId": DRIVE}}],
)
def test_download_refuses_folders_and_packages(graph, item):
    fake = graph({f"/drives/{DRIVE}/items/{item['id']}": (200, item)})
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles("t").download(f"{DRIVE}/{item['id']}", io.BytesIO())
    assert exc.value.kind == FilesErrorKind.UNSUPPORTED
    assert len(fake.requests) == 1


@pytest.mark.parametrize("file_id", ["site:contoso.sharepoint.com,g1,g2", "b!lib"])
def test_download_refuses_sites_and_libraries(graph, file_id):
    fake = graph({})
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles("t").download(file_id, io.BytesIO())
    assert exc.value.kind == FilesErrorKind.UNSUPPORTED
    assert fake.requests == []


def test_download_refuses_large_files_before_reading(graph):
    fake = graph({f"/drives/{DRIVE}/items/01ITEM": (200, {**FILE, "size": 200 * 1024 * 1024})})
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles("t").download(f"{DRIVE}/01ITEM", io.BytesIO())
    assert exc.value.kind == FilesErrorKind.TOO_LARGE
    assert len(fake.requests) == 1


def test_download_stops_when_the_content_is_larger_than_the_limit(graph):
    graph(
        {
            f"/drives/{DRIVE}/items/01ITEM": (200, {**FILE, "size": 10}),
            f"/drives/{DRIVE}/items/01ITEM/content": _redirect,
            f"{DOWNLOAD_HOST}/download": b"x" * 2000,
        }
    )
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles("t").download(f"{DRIVE}/01ITEM", io.BytesIO(), max_bytes=1000)
    assert exc.value.kind == FilesErrorKind.TOO_LARGE


def test_download_refuses_a_redirect_that_is_not_https(graph):
    graph(
        {
            f"/drives/{DRIVE}/items/01ITEM": (200, FILE),
            f"/drives/{DRIVE}/items/01ITEM/content": lambda r: httpx.Response(302, headers={"Location": "http://x/"}),
        }
    )
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles("t").download(f"{DRIVE}/01ITEM", io.BytesIO())
    assert exc.value.kind == FilesErrorKind.UNAVAILABLE


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (404, {"error": {"code": "itemNotFound"}}, FilesErrorKind.NOT_FOUND),
        (401, {"error": {"code": "InvalidAuthenticationToken"}}, FilesErrorKind.AUTH),
        (429, {"error": {"code": "TooManyRequests"}}, FilesErrorKind.UNAVAILABLE),
        (403, {"error": {"code": "activityLimitReached"}}, FilesErrorKind.UNAVAILABLE),
        (403, {"error": {"code": "accessDenied", "message": "Access denied"}}, FilesErrorKind.DENIED),
        (503, {}, FilesErrorKind.UNAVAILABLE),
    ],
)
def test_errors(graph, status, body, kind):
    graph({f"/drives/{DRIVE}/items/01ITEM": (status, body)})
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles("t").download(f"{DRIVE}/01ITEM", io.BytesIO())
    assert exc.value.kind == kind


def test_unreachable_service(graph):
    def fail(request):
        raise httpx.ConnectError("refused")

    graph({"/search/query": fail})
    with pytest.raises(FilesError) as exc:
        MicrosoftFiles("t").search("a")
    assert exc.value.kind == FilesErrorKind.UNAVAILABLE
