"""個人のConnectorのファイルの操作：Google Drive（design.md §4.9.7）。サービスは `httpx.MockTransport` で置き換える"""

import io
from collections.abc import Callable
from unittest import mock

import httpx
import pytest

from connector.files import file_service
from connector.files.base import FilesError, FilesErrorKind, FilesHTTP, FileType
from connector.files.google import DOCX, GoogleDrive
from connector.files.microsoft import MicrosoftFiles

API = "/drive/v3"
Handler = Callable[[httpx.Request], httpx.Response]


class FakeDrive:
    """Google Drive APIの口。パスごとに決めた応答を返し、受けた要求を記録する"""

    def __init__(self, routes: dict[str, Handler | tuple[int, dict] | bytes]):
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = request.url.path.removeprefix(API)
        if request.url.params.get("alt") == "media":
            key += "?media"
        route = self.routes.get(key)
        if route is None:
            return httpx.Response(404, json={"error": {"code": 404, "message": "File not found"}})
        if callable(route):
            return route(request)
        if isinstance(route, bytes):
            return httpx.Response(200, content=route)
        status, body = route
        return httpx.Response(status, json=body)

    def params(self, index: int = 0) -> dict[str, str]:
        return dict(self.requests[index].url.params)


@pytest.fixture(name="drive")
def fixture_drive():
    def make(routes):
        fake = FakeDrive(routes)
        patcher = mock.patch.object(FilesHTTP, "transport", httpx.MockTransport(fake))
        patcher.start()
        made.append(patcher)
        return fake

    made: list = []
    yield make
    for patcher in made:
        patcher.stop()


FILE = {
    "id": "f1",
    "name": "見積書.pdf",
    "mimeType": "application/pdf",
    "modifiedTime": "2026-12-01T09:00:00.000Z",
    "size": "2048",
    "version": "7",
    "webViewLink": "https://drive.google.com/file/d/f1/view",
}
DOC = {"id": "d1", "name": "議事録", "mimeType": "application/vnd.google-apps.document", "version": "3"}


def test_search_builds_the_query(drive):
    fake = drive({"/files": (200, {"files": [FILE, DOC], "nextPageToken": "next-1"})})
    listing = GoogleDrive("access-1").search(
        "取引先's 一覧", file_type=FileType.SPREADSHEET, modified_after="2026-11-01", page_token="p0"
    )

    params = fake.params()
    assert params["q"] == (
        "trashed = false and fullText contains '取引先\\'s 一覧' and "
        "(mimeType = 'application/vnd.google-apps.spreadsheet' or "
        "mimeType = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' or "
        "mimeType = 'application/vnd.ms-excel' or mimeType = 'text/csv') and "
        "modifiedTime > '2026-11-01T00:00:00'"
    )
    assert params["corpora"] == "allDrives"
    assert params["supportsAllDrives"] == params["includeItemsFromAllDrives"] == "true"
    assert params["pageToken"] == "p0"
    assert "orderBy" not in params  # fullText では並べ替えられない
    assert fake.requests[0].headers["Authorization"] == "Bearer access-1"
    assert listing.next_page_token == "next-1"
    pdf, doc = listing.entries
    assert (pdf.id, pdf.name, pdf.kind, pdf.size, pdf.version, pdf.export_as) == (
        "f1",
        "見積書.pdf",
        "application/pdf",
        2048,
        "7",
        "",
    )
    assert (doc.kind, doc.export_as, doc.size) == ("Google Docs", "docx", None)


def test_search_escapes_backslashes(drive):
    fake = drive({"/files": (200, {"files": []})})
    GoogleDrive("t").search("a\\b", file_type=FileType.IMAGE)
    assert fake.params()["q"] == "trashed = false and fullText contains 'a\\\\b' and mimeType contains 'image/'"


def test_list_top_adds_shared_drives(drive):
    folder = {"id": "fo1", "name": "経理", "mimeType": "application/vnd.google-apps.folder"}
    fake = drive(
        {
            "/files": (200, {"files": [folder, FILE]}),
            "/drives": (200, {"drives": [{"id": "sd1", "name": "全社共有"}]}),
        }
    )
    listing = GoogleDrive("t").list()
    assert fake.params()["q"] == "'root' in parents and trashed = false"
    assert fake.params()["orderBy"] == "folder,name"
    assert [(e.id, e.kind, e.is_folder) for e in listing.entries] == [
        ("sd1", "shared drive", True),
        ("fo1", "folder", True),
        ("f1", "application/pdf", False),
    ]


def test_list_folder_and_next_pages_do_not_add_shared_drives(drive):
    fake = drive({"/files": (200, {"files": [FILE]})})
    GoogleDrive("t").list("fo1")
    GoogleDrive("t").list(page_token="p1")
    assert fake.params(0)["q"] == "'fo1' in parents and trashed = false"
    assert fake.params(1)["pageToken"] == "p1"
    assert all(r.url.path.endswith("/files") for r in fake.requests)


def test_download_a_file(drive):
    fake = drive({"/files/f1": (200, FILE), "/files/f1?media": b"%PDF-1.7 content"})
    out = io.BytesIO()
    downloaded = GoogleDrive("t").download("f1", out)
    assert out.getvalue() == b"%PDF-1.7 content"
    assert (downloaded.name, downloaded.mime_type, downloaded.size) == ("見積書.pdf", "application/pdf", 16)
    assert downloaded.entry.version == "7"
    assert fake.params(1)["supportsAllDrives"] == "true"


def test_download_exports_google_documents(drive):
    def export(request: httpx.Request) -> httpx.Response:
        assert request.url.params["mimeType"] == DOCX
        return httpx.Response(200, content=b"PK docx")

    drive({"/files/d1": (200, DOC), "/files/d1/export": export})
    out = io.BytesIO()
    downloaded = GoogleDrive("t").download("d1", out)
    assert (downloaded.name, downloaded.mime_type, downloaded.entry.export_as) == ("議事録.docx", DOCX, "docx")
    assert out.getvalue() == b"PK docx"


def test_download_follows_a_shortcut(drive):
    shortcut = {
        "id": "s1",
        "name": "見積書へのショートカット",
        "mimeType": "application/vnd.google-apps.shortcut",
        "shortcutDetails": {"targetId": "f1"},
    }
    drive({"/files/s1": (200, shortcut), "/files/f1": (200, FILE), "/files/f1?media": b"pdf"})
    downloaded = GoogleDrive("t").download("s1", io.BytesIO())
    assert downloaded.entry.id == "f1"


@pytest.mark.parametrize(
    "item",
    [
        {"id": "x", "name": "フォルダ", "mimeType": "application/vnd.google-apps.folder"},
        {"id": "x", "name": "アンケート", "mimeType": "application/vnd.google-apps.form"},
    ],
)
def test_download_refuses_folders_and_other_google_files(drive, item):
    fake = drive({"/files/x": (200, item)})
    with pytest.raises(FilesError) as exc:
        GoogleDrive("t").download("x", io.BytesIO())
    assert exc.value.kind == FilesErrorKind.UNSUPPORTED
    assert len(fake.requests) == 1


def test_download_refuses_large_files_before_reading(drive):
    fake = drive({"/files/f1": (200, {**FILE, "size": str(200 * 1024 * 1024)})})
    with pytest.raises(FilesError) as exc:
        GoogleDrive("t").download("f1", io.BytesIO())
    assert exc.value.kind == FilesErrorKind.TOO_LARGE
    assert len(fake.requests) == 1


def test_download_stops_when_the_content_is_larger_than_the_limit(drive):
    drive({"/files/d1": (200, DOC), "/files/d1/export": lambda r: httpx.Response(200, content=b"x" * 2000)})
    with pytest.raises(FilesError) as exc:
        GoogleDrive("t").download("d1", io.BytesIO(), max_bytes=1000)
    assert exc.value.kind == FilesErrorKind.TOO_LARGE


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (404, {"error": {"message": "File not found: f1"}}, FilesErrorKind.NOT_FOUND),
        (401, {"error": {"message": "Invalid Credentials"}}, FilesErrorKind.AUTH),
        (429, {"error": {"message": "Rate"}}, FilesErrorKind.UNAVAILABLE),
        (403, {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}, FilesErrorKind.UNAVAILABLE),
        (403, {"error": {"errors": [{"reason": "cannotDownloadFile"}], "message": "No"}}, FilesErrorKind.DENIED),
        (500, {}, FilesErrorKind.UNAVAILABLE),
    ],
)
def test_errors(drive, status, body, kind):
    drive({"/files/f1": (status, body)})
    with pytest.raises(FilesError) as exc:
        GoogleDrive("t").download("f1", io.BytesIO())
    assert exc.value.kind == kind


def test_export_size_limit(drive):
    body = {"error": {"errors": [{"reason": "exportSizeLimitExceeded"}], "message": "too large"}}
    drive({"/files/d1": (200, DOC), "/files/d1/export": (403, body)})
    with pytest.raises(FilesError) as exc:
        GoogleDrive("t").download("d1", io.BytesIO())
    assert exc.value.kind == FilesErrorKind.TOO_LARGE


def test_unreachable_service(drive):
    def fail(request):
        raise httpx.ConnectError("refused")

    drive({"/files": fail})
    with pytest.raises(FilesError) as exc:
        GoogleDrive("t").search("a")
    assert exc.value.kind == FilesErrorKind.UNAVAILABLE


def test_file_service_by_service():
    assert isinstance(file_service("google", "t"), GoogleDrive)
    assert isinstance(file_service("microsoft", "t"), MicrosoftFiles)
    with pytest.raises(FilesError) as exc:
        file_service("other", "t")
    assert exc.value.kind == FilesErrorKind.UNSUPPORTED
