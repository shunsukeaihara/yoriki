"""個人のConnectorのファイルの操作（design.md §4.9.7）。サービス（Google Drive、Microsoft）に共通の形。

操作は検索・一覧・取得の読取りだけ。サービスへの要求は本人のaccess tokenで行い、DjangoのDBには触らない（Runnerは
別のスレッドで動かし、待つ間にAttemptのleaseを延ばすため）。tokenの取得・更新は呼び出し側が先に行う。
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import BinaryIO, ClassVar

import httpx

# 1回の検索・一覧で返す件数
PAGE_SIZE = 50
# 取得する1つのファイルの大きさの上限（バイト）
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
# サービスへの要求の待ち時間（秒）。取得は読む間の待ち時間で、全体の時間ではない
TIMEOUT = httpx.Timeout(60, connect=10)


class FileType(StrEnum):
    """検索の種類の絞り込み（Toolの引数の値）"""

    FOLDER = "folder"
    DOCUMENT = "document"
    SPREADSHEET = "spreadsheet"
    PRESENTATION = "presentation"
    PDF = "pdf"
    IMAGE = "image"


class FilesErrorKind(StrEnum):
    """失敗の種類。エージェントへの結果と記録に使う"""

    NOT_FOUND = "not_found"  # ない、または本人に見えない
    TOO_LARGE = "too_large"  # 大きさの上限を超えた
    UNSUPPORTED = "unsupported"  # 取得できない種類（フォルダ、フォーム等）
    AUTH = "auth"  # tokenを受け付けない（同意を取り消された等）
    DENIED = "denied"  # サービスが断った（取得を禁じたファイル、回数の上限等）
    UNAVAILABLE = "unavailable"  # サービスに届かない、一時的な失敗


class FilesError(Exception):
    """メッセージはエージェントに見せてよい内容だけにする（tokenを含めない）"""

    def __init__(self, kind: FilesErrorKind, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class FileEntry:
    id: str
    name: str
    mime_type: str
    # 表示用の種類（`folder`、`shared drive`、`Google Docs` 等。なければMIMEの型）
    kind: str
    is_folder: bool = False
    modified: str = ""
    size: int | None = None
    # サービスの版（Google Driveは `version`、Microsoftは中身の版の `cTag`）
    version: str = ""
    web_url: str = ""
    # 取得するときに書き出す形式の拡張子（Googleの文書は docx 等）。そのまま取るものは空
    export_as: str = ""


@dataclass(frozen=True)
class FileListing:
    entries: list[FileEntry]
    next_page_token: str = ""


@dataclass(frozen=True)
class Downloaded:
    """取得したファイル。中身は呼び出し側が渡した `out` に書いた"""

    entry: FileEntry
    # 保存する名前（書き出したものは拡張子を付ける）
    name: str
    mime_type: str
    size: int


class FilesHTTP:
    """サービスへのHTTPの要求。テストでは `transport` を差し替える"""

    transport: ClassVar[httpx.BaseTransport | None] = None

    @classmethod
    def client(cls, access_token: str) -> httpx.Client:
        return httpx.Client(
            timeout=TIMEOUT,
            trust_env=False,
            transport=cls.transport,
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )

    @classmethod
    def anonymous(cls) -> httpx.Client:
        """tokenを付けない要求（サービスが返した、署名済みの取得のURL）"""
        return httpx.Client(timeout=TIMEOUT, trust_env=False, transport=cls.transport)


class FileService:
    """サービスごとの操作"""

    def search(
        self, query: str, *, file_type: FileType | None = None, modified_after: str = "", page_token: str = ""
    ) -> FileListing:
        raise NotImplementedError

    def list(self, folder: str = "", *, page_token: str = "") -> FileListing:
        raise NotImplementedError

    def download(self, file_id: str, out: BinaryIO, *, max_bytes: int = MAX_DOWNLOAD_BYTES) -> Downloaded:
        raise NotImplementedError


def too_large(size: int, max_bytes: int) -> str:
    return f"The file is too large to download ({size:,} bytes; the limit is {max_bytes:,} bytes)."


def copy_limited(response: httpx.Response, out: BinaryIO, max_bytes: int) -> int:
    """応答の中身を `out` に書く。上限を超えたら止める。読む途中の通信の失敗は呼び出し側で扱う"""
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > max_bytes:
            raise FilesError(FilesErrorKind.TOO_LARGE, too_large(size, max_bytes))
        out.write(chunk)
    return size
