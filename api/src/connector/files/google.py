"""Google Drive（API v3）のファイルの操作（design.md §4.9.7）。

マイドライブ、共有ドライブ、本人に共有されたファイルのすべてを扱う（`supportsAllDrives`・
`includeItemsFromAllDrives`）。検索の条件（`q`）はエージェントに書かせず、引数から組み立てる。Googleの文書・
スプレッドシート・スライドは docx・xlsx・pptx に書き出して取る。
"""

import logging
from datetime import date
from typing import Any, BinaryIO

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
)

logger = logging.getLogger(__name__)

API = "https://www.googleapis.com/drive/v3"
FOLDER = "application/vnd.google-apps.folder"
SHORTCUT = "application/vnd.google-apps.shortcut"
GOOGLE_APPS = "application/vnd.google-apps."
FIELDS = "id,name,mimeType,modifiedTime,size,version,webViewLink,shortcutDetails"
ALL_DRIVES = {"supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
# Googleの形式：（表示名、書き出す形式、拡張子）
EXPORTS = {
    "application/vnd.google-apps.document": ("Google Docs", DOCX, "docx"),
    "application/vnd.google-apps.spreadsheet": ("Google Sheets", XLSX, "xlsx"),
    "application/vnd.google-apps.presentation": ("Google Slides", PPTX, "pptx"),
}
TYPE_MIMES = {
    FileType.FOLDER: (FOLDER,),
    FileType.DOCUMENT: ("application/vnd.google-apps.document", DOCX, "application/msword"),
    FileType.SPREADSHEET: ("application/vnd.google-apps.spreadsheet", XLSX, "application/vnd.ms-excel", "text/csv"),
    FileType.PRESENTATION: ("application/vnd.google-apps.presentation", PPTX, "application/vnd.ms-powerpoint"),
    FileType.PDF: ("application/pdf",),
}


def _quote(value: str) -> str:
    """`q` の文字列の値（`'` で囲み、`\\` と `'` を前置きで逃がす）"""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _type_condition(file_type: FileType) -> str:
    if file_type == FileType.IMAGE:
        return "mimeType contains 'image/'"
    return "(" + " or ".join(f"mimeType = {_quote(m)}" for m in TYPE_MIMES[file_type]) + ")"


def _entry(item: dict[str, Any]) -> FileEntry:
    mime = str(item.get("mimeType") or "")
    export = EXPORTS.get(mime)
    if mime == FOLDER:
        kind = "folder"
    elif mime == SHORTCUT:
        kind = "shortcut"
    elif export:
        kind = export[0]
    else:
        kind = mime.removeprefix(GOOGLE_APPS) if mime.startswith(GOOGLE_APPS) else mime or "file"
    size = item.get("size")
    return FileEntry(
        id=str(item.get("id") or ""),
        name=str(item.get("name") or ""),
        mime_type=mime,
        kind=kind,
        is_folder=mime == FOLDER,
        modified=str(item.get("modifiedTime") or ""),
        size=int(size) if size is not None else None,
        version=str(item.get("version") or ""),
        web_url=str(item.get("webViewLink") or ""),
        export_as=export[2] if export else "",
    )


def _error(response: httpx.Response, *, file_id: str = "") -> FilesError:
    try:
        error = response.json().get("error") or {}
    except ValueError:
        error = {}
    reasons = {str(e.get("reason") or "") for e in error.get("errors") or [] if isinstance(e, dict)}
    message = str(error.get("message") or response.reason_phrase or "")
    status = response.status_code
    if status == 404:
        return FilesError(FilesErrorKind.NOT_FOUND, f"File {file_id} was not found or is not visible to the user.")
    if status == 401:
        return FilesError(FilesErrorKind.AUTH, "Google Drive did not accept the user's authorization.")
    if "exportSizeLimitExceeded" in reasons:
        return FilesError(
            FilesErrorKind.TOO_LARGE, "The file is too large to export from Google Drive (limit about 10 MB)."
        )
    if status == 429 or status >= 500 or reasons & {"userRateLimitExceeded", "rateLimitExceeded"}:
        return FilesError(FilesErrorKind.UNAVAILABLE, f"Google Drive is busy or unavailable ({status}). Try later.")
    logger.info("Google Driveが要求を断った: status=%s reasons=%s", status, sorted(reasons))
    return FilesError(FilesErrorKind.DENIED, f"Google Drive refused the request ({status}): {message}")


class GoogleDrive(FileService):
    def __init__(self, access_token: str):
        self.access_token = access_token

    def _get(self, client: httpx.Client, path: str, params: dict[str, str], *, file_id: str = "") -> dict[str, Any]:
        try:
            response = client.get(f"{API}{path}", params=params)
        except httpx.HTTPError as exc:
            raise FilesError(
                FilesErrorKind.UNAVAILABLE, f"Could not reach Google Drive ({type(exc).__name__})."
            ) from exc
        if response.status_code != 200:
            raise _error(response, file_id=file_id)
        return response.json()

    def _files(self, client: httpx.Client, q: str, page_token: str, *, order_by: str = "") -> FileListing:
        params = {
            "q": q,
            "corpora": "allDrives",
            "pageSize": str(PAGE_SIZE),
            "fields": f"nextPageToken,files({FIELDS})",
            **ALL_DRIVES,
        }
        if order_by:
            params["orderBy"] = order_by
        if page_token:
            params["pageToken"] = page_token
        payload = self._get(client, "/files", params)
        return FileListing(
            [_entry(item) for item in payload.get("files") or []], str(payload.get("nextPageToken") or "")
        )

    def search(
        self, query: str, *, file_type: FileType | None = None, modified_after: str = "", page_token: str = ""
    ) -> FileListing:
        # 名前と本文（`fullText` は名前も含む）で探す。並びは関連の順（`fullText` では orderBy を使えない）
        conditions = ["trashed = false"]
        if query.strip():
            conditions.append(f"fullText contains {_quote(query.strip())}")
        if file_type is not None:
            conditions.append(_type_condition(file_type))
        if modified_after:
            conditions.append(f"modifiedTime > {_quote(date.fromisoformat(modified_after).isoformat() + 'T00:00:00')}")
        with FilesHTTP.client(self.access_token) as client:
            return self._files(client, " and ".join(conditions), page_token)

    def list(self, folder: str = "", *, page_token: str = "") -> FileListing:
        """フォルダ（共有ドライブのIDなら、その直下）の中。指定しなければマイドライブの直下と、最初のページの前に
        共有ドライブの一覧"""
        with FilesHTTP.client(self.access_token) as client:
            listing = self._files(
                client,
                f"{_quote(folder or 'root')} in parents and trashed = false",
                page_token,
                order_by="folder,name",
            )
            if folder or page_token:
                return listing
            drives = self._get(client, "/drives", {"pageSize": "100", "fields": "drives(id,name)"})
        shared = [
            FileEntry(
                id=str(d["id"]), name=str(d.get("name") or ""), mime_type=FOLDER, kind="shared drive", is_folder=True
            )
            for d in drives.get("drives") or []
        ]
        return FileListing([*shared, *listing.entries], listing.next_page_token)

    def download(self, file_id: str, out: BinaryIO, *, max_bytes: int = MAX_DOWNLOAD_BYTES) -> Downloaded:
        with FilesHTTP.client(self.access_token) as client:
            params = {"fields": FIELDS, "supportsAllDrives": "true"}
            item = self._get(client, f"/files/{file_id}", params, file_id=file_id)
            if item.get("mimeType") == SHORTCUT:
                # ショートカットは指す先を取る（1段だけ）
                target = str((item.get("shortcutDetails") or {}).get("targetId") or "")
                if not target:
                    raise FilesError(FilesErrorKind.NOT_FOUND, f"The shortcut {file_id} has no target.")
                item = self._get(client, f"/files/{target}", params, file_id=target)
            entry = _entry(item)
            if entry.is_folder or entry.mime_type == SHORTCUT:
                raise FilesError(
                    FilesErrorKind.UNSUPPORTED,
                    f"{file_id} is a folder. List it with files_list and download the files in it.",
                )
            export = EXPORTS.get(entry.mime_type)
            if entry.mime_type.startswith(GOOGLE_APPS) and export is None:
                raise FilesError(
                    FilesErrorKind.UNSUPPORTED,
                    f"This kind of file ({entry.kind}) cannot be downloaded. Only Docs, Sheets and Slides are "
                    "exported (as docx, xlsx and pptx).",
                )
            if entry.size is not None and entry.size > max_bytes:
                raise FilesError(FilesErrorKind.TOO_LARGE, _too_large(entry.size, max_bytes))
            if export:
                url, query = f"{API}/files/{entry.id}/export", {"mimeType": export[1]}
                name, mime = _with_extension(entry.name, export[2]), export[1]
            else:
                url, query = f"{API}/files/{entry.id}", {"alt": "media", "supportsAllDrives": "true"}
                name, mime = entry.name, entry.mime_type
            size = _stream(client, url, query, out, max_bytes, file_id=entry.id)
        return Downloaded(entry=entry, name=name, mime_type=mime, size=size)


def _with_extension(name: str, extension: str) -> str:
    return name if name.lower().endswith(f".{extension}") else f"{name}.{extension}"


def _too_large(size: int, max_bytes: int) -> str:
    return f"The file is too large to download ({size:,} bytes; the limit is {max_bytes:,} bytes)."


def _stream(
    client: httpx.Client, url: str, params: dict[str, str], out: BinaryIO, max_bytes: int, *, file_id: str
) -> int:
    try:
        with client.stream("GET", url, params=params) as response:
            if response.status_code != 200:
                response.read()
                raise _error(response, file_id=file_id)
            size = 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    raise FilesError(FilesErrorKind.TOO_LARGE, _too_large(size, max_bytes))
                out.write(chunk)
    except httpx.HTTPError as exc:
        raise FilesError(
            FilesErrorKind.UNAVAILABLE, f"Could not read the file from Google Drive ({type(exc).__name__})."
        ) from exc
    return size
