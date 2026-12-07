"""Microsoft Graph（OneDrive・SharePoint）のファイルの操作（design.md §4.9.7）。

検索はMicrosoft Search API（`/search/query`、`driveItem`）で、本人のOneDriveと、本人が見られるSharePointのサイト・
本人に共有されたファイルをまとめて探す。検索の条件（KQL）はエージェントに書かせず、引数から組み立てる。

IDはドライブとアイテムの組なので、Yorikiが1つの文字列にする：ファイル・フォルダは `{driveId}/{itemId}`、
ドキュメントライブラリ（ドライブ）は `{driveId}`、SharePointのサイトは `site:{siteId}`。Officeの文書はそのまま取る。
"""

import logging
import mimetypes
import re
from datetime import date
from typing import Any, BinaryIO
from urllib.parse import parse_qs, quote, urlsplit

import httpx

from .base import (
    MAX_DOWNLOAD_BYTES,
    PAGE_SIZE,
    Downloaded,
    FileEntry,
    FileListing,
    FilesError,
    FilesErrorKind,
    FileService,
    FilesHTTP,
    FileType,
    copy_limited,
    too_large,
)

logger = logging.getLogger(__name__)

API = "https://graph.microsoft.com/v1.0"
SELECT = "id,name,size,lastModifiedDateTime,eTag,cTag,webUrl,file,folder,package,parentReference,remoteItem"
SITE_PREFIX = "site:"
# ドライブ・アイテム・サイトのIDに使われる文字（サイトのIDは `{ホスト名},{GUID},{GUID}`）
_ID = re.compile(r"[A-Za-z0-9!_\-.,]+")
# 種類の絞り込み（KQLの `filetype:`）
TYPE_EXTENSIONS = {
    FileType.DOCUMENT: ("docx", "doc", "docm", "rtf", "txt"),
    FileType.SPREADSHEET: ("xlsx", "xls", "xlsm", "csv"),
    FileType.PRESENTATION: ("pptx", "ppt", "pptm"),
    FileType.PDF: ("pdf",),
    FileType.IMAGE: ("png", "jpg", "jpeg", "gif", "bmp", "tif", "tiff", "webp", "heic"),
}
REDIRECTS = (301, 302, 303, 307, 308)


def _segment(value: str, file_id: str) -> str:
    """URLのパスに入れるID。エージェントが渡した値なので、IDの形でなければ断る"""
    if not _ID.fullmatch(value) or set(value) == {"."}:
        raise FilesError(FilesErrorKind.NOT_FOUND, f"{file_id} is not an id from files_search or files_list.")
    return quote(value, safe="!,")


def _split(file_id: str) -> tuple[str, str]:
    """`{driveId}/{itemId}` を分ける。サイト・ドライブのIDなら itemId は空"""
    if file_id.startswith(SITE_PREFIX):
        return file_id, ""
    drive_id, _, item_id = file_id.partition("/")
    _segment(drive_id, file_id)
    if item_id:
        _segment(item_id, file_id)
    return drive_id, item_id


def _quote_term(term: str) -> str:
    """KQLの語。`"` で囲んで、演算子（AND・OR・`property:value` 等）として読ませない。KQLは囲みの中の `"` を逃がせない
    ので除く"""
    return '"' + term.replace('"', "") + '"'


def query_string(query: str, *, file_type: FileType | None = None, modified_after: str = "") -> str:
    parts = [_quote_term(t) for t in query.split() if t.replace('"', "")]
    if file_type == FileType.FOLDER:
        parts.append("IsContainer:true")
    elif file_type is not None:
        parts.append("(" + " OR ".join(f"filetype:{e}" for e in TYPE_EXTENSIONS[file_type]) + ")")
    if modified_after:
        parts.append(f"LastModifiedTime>={date.fromisoformat(modified_after).isoformat()}")
    return " ".join(parts)


def _entry(item: dict[str, Any], *, drive_id: str = "") -> FileEntry:
    # 本人のOneDriveに追加した、ほかの人のファイル・フォルダは、元のアイテムを指す
    source = item.get("remoteItem") or item
    drive_id = str((source.get("parentReference") or {}).get("driveId") or drive_id)
    name = str(item.get("name") or source.get("name") or "")
    mime = ""
    is_folder = "folder" in source
    if is_folder:
        kind = "folder"
    elif "package" in source:
        # OneNoteのノートブック等。中を一覧できず、取得もできない
        kind = f"{(source.get('package') or {}).get('type') or 'package'} package"
    else:
        # 検索の結果は `file` を含まないことがあるので、名前から推す
        mime = str((source.get("file") or {}).get("mimeType") or "") or (mimetypes.guess_type(name)[0] or "")
        kind = mime or "file"
    size = source.get("size")
    return FileEntry(
        id=f"{drive_id}/{source.get('id') or ''}",
        name=name,
        mime_type=mime,
        kind=kind,
        is_folder=is_folder,
        modified=str(source.get("lastModifiedDateTime") or item.get("lastModifiedDateTime") or ""),
        size=int(size) if isinstance(size, int | str) and str(size).isdigit() else None,
        version=str(source.get("cTag") or source.get("eTag") or ""),
        web_url=str(source.get("webUrl") or item.get("webUrl") or ""),
    )


def _error(response: httpx.Response, *, file_id: str = "") -> FilesError:
    try:
        error = response.json().get("error") or {}
    except (ValueError, AttributeError):
        error = {}
    code = str(error.get("code") or "") if isinstance(error, dict) else ""
    message = str(error.get("message") or "") if isinstance(error, dict) else ""
    status = response.status_code
    if status == 404:
        return FilesError(
            FilesErrorKind.NOT_FOUND, f"{file_id or 'The item'} was not found or is not visible to the user."
        )
    if status == 401:
        return FilesError(FilesErrorKind.AUTH, "Microsoft did not accept the user's authorization.")
    if status == 429 or status >= 500 or code in {"activityLimitReached", "serviceNotAvailable"}:
        return FilesError(FilesErrorKind.UNAVAILABLE, f"Microsoft 365 is busy or unavailable ({status}). Try later.")
    logger.info("Microsoft Graphが要求を断った: status=%s code=%s", status, code)
    return FilesError(
        FilesErrorKind.DENIED, f"Microsoft 365 refused the request ({status}): {message or response.reason_phrase}"
    )


def _unreachable(exc: httpx.HTTPError) -> FilesError:
    return FilesError(FilesErrorKind.UNAVAILABLE, f"Could not reach Microsoft 365 ({type(exc).__name__}).")


def _skiptoken(payload: dict[str, Any]) -> str:
    """次のページ。`@odata.nextLink` のURLはそのまま渡さず（エージェントが書き換えられる）、`$skiptoken` だけを取る"""
    link = str(payload.get("@odata.nextLink") or "")
    return (parse_qs(urlsplit(link).query).get("$skiptoken") or [""])[0] if link else ""


class MicrosoftFiles(FileService):
    def __init__(self, access_token: str):
        self.access_token = access_token

    def _request(
        self, client: httpx.Client, method: str, path: str, *, file_id: str = "", **kwargs: Any
    ) -> dict[str, Any]:
        try:
            response = client.request(method, f"{API}{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise _unreachable(exc) from exc
        if response.status_code != 200:
            raise _error(response, file_id=file_id)
        return response.json()

    def search(
        self, query: str, *, file_type: FileType | None = None, modified_after: str = "", page_token: str = ""
    ) -> FileListing:
        q = query_string(query, file_type=file_type, modified_after=modified_after)
        if not q:
            raise FilesError(FilesErrorKind.UNSUPPORTED, "Give words to search for, or file_type or modified_after.")
        if page_token and not page_token.isdigit():
            raise FilesError(FilesErrorKind.UNSUPPORTED, "page_token must be the next_page_token of an earlier result.")
        start = int(page_token or 0)
        body = {
            "requests": [{"entityTypes": ["driveItem"], "query": {"queryString": q}, "from": start, "size": PAGE_SIZE}]
        }
        with FilesHTTP.client(self.access_token) as client:
            payload = self._request(client, "POST", "/search/query", json=body)
        containers = [c for r in payload.get("value") or [] for c in r.get("hitsContainers") or []]
        hits = [h for c in containers for h in c.get("hits") or []]
        entries = [
            _entry(resource)
            for h in hits
            if (resource := h.get("resource") or {}).get("id")
            and (resource.get("parentReference") or {}).get("driveId")
        ]
        more = any(c.get("moreResultsAvailable") for c in containers)
        return FileListing(entries, str(start + len(hits)) if more and hits else "")

    def list(self, folder: str = "", *, page_token: str = "") -> FileListing:
        """フォルダ・ドキュメントライブラリの中、サイトのドキュメントライブラリ。指定しなければ本人のOneDriveの直下と、
        最初のページの前に本人がフォローしているSharePointのサイト"""
        params = {"$select": SELECT, "$top": str(PAGE_SIZE)}
        if page_token:
            params["$skiptoken"] = page_token
        with FilesHTTP.client(self.access_token) as client:
            if folder.startswith(SITE_PREFIX):
                site = _segment(folder.removeprefix(SITE_PREFIX), folder)
                payload = self._request(
                    client,
                    "GET",
                    f"/sites/{site}/drives",
                    file_id=folder,
                    params={**params, "$select": "id,name,webUrl,lastModifiedDateTime"},
                )
                libraries = [
                    FileEntry(
                        id=str(d["id"]),
                        name=str(d.get("name") or ""),
                        mime_type="",
                        kind="document library",
                        is_folder=True,
                        modified=str(d.get("lastModifiedDateTime") or ""),
                        web_url=str(d.get("webUrl") or ""),
                    )
                    for d in payload.get("value") or []
                    if d.get("id")
                ]
                return FileListing(libraries, _skiptoken(payload))
            if folder:
                drive_id, item_id = _split(folder)
                drive = _segment(drive_id, folder)
                path = f"/drives/{drive}/items/{_segment(item_id, folder)}" if item_id else f"/drives/{drive}/root"
                payload = self._request(client, "GET", f"{path}/children", file_id=folder, params=params)
                return self._children(payload, drive_id)
            try:
                payload = self._request(client, "GET", "/me/drive/root/children", params=params)
            except FilesError as exc:
                # OneDriveを持たない人（ライセンスがない等）でも、SharePointのサイトは見せる
                if exc.kind != FilesErrorKind.NOT_FOUND or page_token:
                    raise
                payload = {}
            own = self._children(payload)
            if page_token:
                return own
            followed = self._request(client, "GET", "/me/followedSites", params={"$select": "id,displayName,webUrl"})
        sites = [
            FileEntry(
                id=f"{SITE_PREFIX}{s['id']}",
                name=str(s.get("displayName") or s.get("webUrl") or ""),
                mime_type="",
                kind="SharePoint site",
                is_folder=True,
                web_url=str(s.get("webUrl") or ""),
            )
            for s in followed.get("value") or []
            if s.get("id")
        ]
        return FileListing([*sites, *own.entries], own.next_page_token)

    @staticmethod
    def _children(payload: dict[str, Any], drive_id: str = "") -> FileListing:
        return FileListing(
            [_entry(item, drive_id=drive_id) for item in payload.get("value") or [] if item.get("id")],
            _skiptoken(payload),
        )

    def download(self, file_id: str, out: BinaryIO, *, max_bytes: int = MAX_DOWNLOAD_BYTES) -> Downloaded:
        drive_id, item_id = _split(file_id)
        if not item_id:
            raise FilesError(
                FilesErrorKind.UNSUPPORTED,
                f"{file_id} is a SharePoint site or a document library. List it with files_list and download the "
                "files in it.",
            )
        with FilesHTTP.client(self.access_token) as client:
            item = self._item(client, drive_id, item_id, file_id)
            if remote := item.get("remoteItem"):
                # ほかの人のドライブのアイテム（1段だけ）
                drive_id = str((remote.get("parentReference") or {}).get("driveId") or "")
                item_id = str(remote.get("id") or "")
                if not (drive_id and item_id):
                    raise FilesError(FilesErrorKind.NOT_FOUND, f"The shared item {file_id} has no target.")
                item = self._item(client, drive_id, item_id, file_id)
            entry = _entry(item, drive_id=drive_id)
            if entry.is_folder:
                raise FilesError(
                    FilesErrorKind.UNSUPPORTED,
                    f"{file_id} is a folder. List it with files_list and download the files in it.",
                )
            if "file" not in item:
                raise FilesError(FilesErrorKind.UNSUPPORTED, f"This kind of item ({entry.kind}) cannot be downloaded.")
            if entry.size is not None and entry.size > max_bytes:
                raise FilesError(FilesErrorKind.TOO_LARGE, too_large(entry.size, max_bytes))
            path = f"{API}/drives/{_segment(drive_id, file_id)}/items/{_segment(item_id, file_id)}/content"
            size = self._content(client, path, out, max_bytes, file_id=entry.id)
        return Downloaded(
            entry=entry, name=entry.name, mime_type=entry.mime_type or "application/octet-stream", size=size
        )

    def _item(self, client: httpx.Client, drive_id: str, item_id: str, file_id: str) -> dict[str, Any]:
        path = f"/drives/{_segment(drive_id, file_id)}/items/{_segment(item_id, file_id)}"
        return self._request(client, "GET", path, file_id=file_id, params={"$select": SELECT})

    @staticmethod
    def _content(client: httpx.Client, url: str, out: BinaryIO, max_bytes: int, *, file_id: str) -> int:
        """中身を取る。Graphは署名済みの短命のURLへリダイレクトするので、そこへはtokenを付けずに取りに行く"""
        try:
            with client.stream("GET", url) as response:
                if response.status_code == 200:
                    return copy_limited(response, out, max_bytes)
                response.read()
                location = response.headers.get("Location", "")
                if response.status_code not in REDIRECTS or not location:
                    raise _error(response, file_id=file_id)
            if urlsplit(location).scheme != "https":
                raise FilesError(FilesErrorKind.UNAVAILABLE, "Microsoft 365 returned an unexpected download address.")
            with FilesHTTP.anonymous() as anonymous, anonymous.stream("GET", location) as response:
                if response.status_code != 200:
                    response.read()
                    raise _error(response, file_id=file_id)
                return copy_limited(response, out, max_bytes)
        except httpx.HTTPError as exc:
            raise FilesError(
                FilesErrorKind.UNAVAILABLE, f"Could not read the file from Microsoft 365 ({type(exc).__name__})."
            ) from exc
