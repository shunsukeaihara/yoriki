"""タスクの版の中身と差分（design.md §11.9）。版の値を、画面に出す文に直して比べる。

Skill・Connector・出口・モデル設定は、版に固定していないので今の名前で出す（消したものはそのことを添える）
"""

import difflib
import json
from collections.abc import Iterable
from typing import Any

from django.utils.translation import gettext as _

from connector.models import Connector
from delivery.models import NotifyContent, NotifyEvent
from skill.models import Skill

from .models import REVISION_FIELDS, TaskDefinitionRevision, TaskInputType

# 行ごとの差分で見せる項目。ほかは値の並びとして、外れた値と加わった値を見せる
TEXT_FIELDS = ("description", "prompt_template", "output_schema", "notification_instructions")


class RevisionNames:
    """版に登録したSkill・Connectorの今の名前。比べる版の分をまとめて読む"""

    def __init__(self, revisions: Iterable[TaskDefinitionRevision]):
        revisions = list(revisions)
        skills = {entry["skill"] for r in revisions for entry in r.skills}
        connectors = {uid for r in revisions for uid in r.connectors}
        self.skills = {s.uid: s for s in Skill.objects.filter(uid__in=skills).only("uid", "name", "deleted")}
        self.connectors = {
            c.uid: c for c in Connector.objects.filter(uid__in=connectors).only("uid", "name", "deleted")
        }

    def skill(self, uid: str) -> str:
        return _named(self.skills.get(uid), uid)

    def connector(self, uid: str) -> str:
        return _named(self.connectors.get(uid), uid)


def _named(obj: Any, uid: str = "") -> str:
    if obj is None:
        return _("%(id)s（削除済み）") % {"id": uid}
    return _("%(name)s（削除済み）") % {"name": obj.name} if obj.deleted else obj.name


def _input_text(item: dict[str, Any]) -> str:
    parts = [str(TaskInputType(item["type"]).label), _("必須") if item.get("required") else _("任意")]
    if item.get("max_length"):
        parts.append(_("%(count)s文字まで") % {"count": item["max_length"]})
    if item.get("choices"):
        parts.append(_("選択肢：%(choices)s") % {"choices": "、".join(item["choices"])})
    if item.get("description"):
        parts.append(item["description"])
    return f"{item['label']}（{item['name']}）：{'・'.join(parts)}"


def _values(revision: TaskDefinitionRevision, field: str, names: RevisionNames) -> list[str]:
    """項目の値を、画面に出す文の並びにする（空なら []）"""
    value = getattr(revision, field)
    values: list[str]
    match field:
        case "skills":
            values = [
                _("%(name)s 版 %(number)s") % {"name": names.skill(e["skill"]), "number": e["version"]} for e in value
            ]
        case "connectors":
            values = [names.connector(uid) for uid in value]
        case "model_profile" | "destination" | "interaction_destination":
            values = [_named(value)] if value else []
        case "handles_sensitive_data":
            values = [_("はい") if value else _("いいえ")]
        case "inputs":
            values = [_input_text(item) for item in value]
        case "output_schema":
            values = [json.dumps(value, ensure_ascii=False, indent=2)] if value else []
        case "notify_events":
            values = [str(NotifyEvent(event).label) for event in value]
        case "notify_content":
            values = [str(NotifyContent(value).label)]
        case _:
            values = [value] if value else []
    return values


def revision_contents(revision: TaskDefinitionRevision, names: RevisionNames) -> list[dict[str, Any]]:
    return [
        {"field": field, "is_text": field in TEXT_FIELDS, "values": _values(revision, field, names)}
        for field in REVISION_FIELDS
    ]


def revision_changes(
    base: TaskDefinitionRevision, revision: TaskDefinitionRevision, names: RevisionNames
) -> list[dict[str, Any]]:
    """base から revision への変更。値そのもので比べる（Skill等の名前が変わっただけでは差分にしない）"""
    changes = []
    for field in REVISION_FIELDS:
        if getattr(base, field) == getattr(revision, field):
            continue
        before, after = _values(base, field, names), _values(revision, field, names)
        lines: list[str] = []
        if field in TEXT_FIELDS:
            lines = list(
                difflib.unified_diff(
                    "\n".join(before).splitlines(), "\n".join(after).splitlines(), "before", "after", n=2, lineterm=""
                )
            )[2:]
            before, after = [], []
        else:
            removed, added = [v for v in before if v not in after], [v for v in after if v not in before]
            # 並びだけが変わった（どちらも空になる）ときは、全体を見せる
            if removed or added:
                before, after = removed, added
        changes.append({"field": field, "lines": lines, "before": before, "after": after})
    return changes
