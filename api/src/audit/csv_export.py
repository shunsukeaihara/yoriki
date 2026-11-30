"""監査ログのCSVの書き出し（design.md §8）"""

import csv
from collections.abc import Iterable, Iterator
from itertools import batched

from auditlog.models import LogEntry
from django.db.models import QuerySet
from django.utils import timezone
from django.utils.translation import gettext as _

from .serializers import ACTIONS, content_type_label, format_changes, related_names

# 一度に書き出す件数の上限（超えるときは書き出さず、絞るよう伝える）
EXPORT_LIMIT = 100_000
# 外部キーの表示名をまとめて引く単位
CHUNK_SIZE = 1000
# Excel等が式として読む先頭の文字。利用者が書いた値（会話の題名等）が式として動かないよう、先頭に ' を付ける
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _action_labels() -> dict[str, str]:
    return {"create": _("作成"), "update": _("変更"), "delete": _("削除"), "access": _("参照")}


def _operation_labels() -> dict[str, str]:
    return {"add": _("追加"), "delete": _("削除")}


def _cell(value) -> str:
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(FORMULA_PREFIXES) else text


def header() -> list[str]:
    return [
        str(_("日時")),
        str(_("操作")),
        str(_("対象の種類")),
        str(_("対象")),
        str(_("対象のID")),
        str(_("操作した人")),
        str(_("操作した人のメールアドレス")),
        str(_("IPアドレス")),
        str(_("変わった項目")),
    ]


def _changes_text(changes: list[dict]) -> str:
    operations = _operation_labels()
    lines = []
    for change in changes:
        if change["operation"]:
            operation = operations.get(change["operation"], change["operation"])
            lines.append(f"{change['verbose_name']}：{operation} {'、'.join(change['objects'])}")
        else:
            old, new = ("—" if v is None else v for v in (change["old"], change["new"]))
            lines.append(f"{change['verbose_name']}：{old} → {new}")
    return "\n".join(lines)


def rows(entries: Iterable[LogEntry]) -> Iterator[list[str]]:
    """1件を1行にする。外部キーの表示名は CHUNK_SIZE 件ごとにまとめて引く"""
    actions = _action_labels()
    system = str(_("システム"))
    for chunk in batched(entries, CHUNK_SIZE, strict=False):
        names = related_names(chunk)
        for entry in chunk:
            if entry.actor is not None:
                # 画面と同じく、表示名がなければメールアドレス
                actor, email = entry.actor.display_name or entry.actor.email, entry.actor.email
            elif entry.actor_email:
                actor, email = "", entry.actor_email
            else:
                actor, email = system, ""
            values = [
                timezone.localtime(entry.timestamp).strftime("%Y-%m-%d %H:%M:%S"),
                actions.get(ACTIONS.get(entry.action, "update"), ""),
                content_type_label(entry.content_type),
                entry.object_repr,
                entry.object_pk,
                actor,
                email,
                entry.remote_addr,
                _changes_text(format_changes(entry, names)),
            ]
            yield [_cell(v) for v in values]


class _Echo:
    """csv.writer の書き先。書いた1行をそのまま返す（StreamingHttpResponse で少しずつ返すため）"""

    def write(self, value: str) -> str:
        return value


def stream(queryset: QuerySet[LogEntry]) -> Iterator[str]:
    """BOM付きのUTF-8で、Excelでそのまま開けるCSVの行を順に返す"""
    writer = csv.writer(_Echo())
    yield "﻿" + writer.writerow(header())
    for row in rows(queryset.iterator(chunk_size=CHUNK_SIZE)):
        yield writer.writerow(row)
