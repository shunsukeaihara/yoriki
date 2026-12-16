"""CSVの書き出しの共通部分（監査ログ・利用量の内訳）。BOM付きのUTF-8で、Excelでそのまま開ける形にする"""

import csv
from collections.abc import Iterable, Iterator

from django.http import StreamingHttpResponse

# Excel等が式として読む先頭の文字。利用者が書いた値（会話の題名等）が式として動かないよう、先頭に ' を付ける
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def cell(value) -> str:
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(FORMULA_PREFIXES) else text


class _Echo:
    """csv.writer の書き先。書いた1行をそのまま返す（StreamingHttpResponse で少しずつ返すため）"""

    def write(self, value: str) -> str:
        return value


def stream(header: list[str], rows: Iterable[list]) -> Iterator[str]:
    """見出しと行を、CSVの行として順に返す。先頭にBOMを付け、各セルは `cell()` で式として動かないようにする"""
    writer = csv.writer(_Echo())
    yield "﻿" + writer.writerow(header)
    for row in rows:
        yield writer.writerow([cell(v) for v in row])


def response(header: list[str], rows: Iterable[list], filename: str) -> StreamingHttpResponse:
    """CSVを添付ファイルとして返す。`filename` はASCIIにする"""
    return StreamingHttpResponse(
        stream(header, rows),
        content_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
