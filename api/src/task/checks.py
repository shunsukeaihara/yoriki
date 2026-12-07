"""タスクのアクセス範囲（authorization.md §5.4）と、タスクのRunの実行許可（authorization.md §6）。

- 保存するとき（`content_errors()`）：定義で使うよう指示するSkill・Connectorがタスクの範囲の中にあるか、
  機密の区分とモデル設定が合うか、プロンプトのテンプレートが入力の項目だけを使うか。
- 実行するとき（`skill_problem()`・`connector_permitted()`・`task_problem()`）：受付時、実行の区切りごと、Connectorの
  操作のたびに、今も有効でタスクの範囲の中にあるかを確かめ直す。定義で指示したかは見ない（指示はアクセス範囲ではない）。
  個人のタスクは本人の今の権限で判定する。
- チャットから起動したRun（`launcher_scope_problem()`・`launcher_skill_problem()`・`launcher_connector_permitted()`）：
  それに加えて、起動した人の今の権限でも判定する（タスクの範囲 ∩ 起動した人の今の権限）。起動できる人はタスクより狭い
  権限を持たないので、起動できる間は、これはタスクの範囲と同じになる（テストで確かめる）。
"""

import re
from typing import Any, Protocol

from django.db.models import Q, QuerySet
from django.utils.translation import gettext as _

from connector.models import Connector, ConnectorAction, ConnectorScope
from delivery.models import Destination, NotifyContent, NotifyEvent
from skill import connectors as skill_connectors
from skill.models import Skill, SkillAction, SkillScope, SkillVersion
from user.models import Department, manageable_department_ids

from .models import TaskAction, TaskScope

# 1つのタスクに登録できるSkill・Connector・入力の項目の数
MAX_TASK_SKILLS = 5
MAX_TASK_CONNECTORS = 10
MAX_INPUTS = 30
# 入力の項目の名前。テンプレートの `{{ inputs.名前 }}` に使う
INPUT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,49}$")
PLACEHOLDER_RE = re.compile(r"\{\{\s*inputs\.([A-Za-z0-9_]+)\s*\}\}")

# タスクの範囲ごとに使えるSkill・Connectorの範囲（authorization.md §5.4）。個人のタスクは本人が使えるもの。
# 部門のタスクの部門のものは、同じ部門のものだけ
SCOPE_SKILLS: dict[int, tuple[int, ...]] = {
    TaskScope.DEPARTMENT: (SkillScope.DEPARTMENT, SkillScope.COMPANY),
    TaskScope.COMPANY: (SkillScope.COMPANY,),
    TaskScope.SYSTEM: (SkillScope.SYSTEM, SkillScope.DEPARTMENT, SkillScope.COMPANY),
}
SCOPE_CONNECTORS: dict[int, tuple[int, ...]] = {
    TaskScope.DEPARTMENT: (ConnectorScope.DEPARTMENT, ConnectorScope.COMPANY),
    TaskScope.COMPANY: (ConnectorScope.COMPANY,),
    TaskScope.SYSTEM: (ConnectorScope.SYSTEM, ConnectorScope.DEPARTMENT, ConnectorScope.COMPANY),
}


class TaskLike(Protocol):
    """範囲の判定に使うタスクの項目（保存前のタスクでもよい）"""

    scope: int
    owner: Any
    department_id: int | None


def skill_allowed(task: TaskLike, skill: Skill) -> bool:
    """このタスクの範囲の中にあるSkillで、今も使える（公開中で停止していない）か"""
    if skill.deleted or skill.suspended or skill.current_version_id is None:
        return False
    if task.scope == TaskScope.PERSONAL:
        return task.owner is not None and skill.can(task.owner, SkillAction.USE)
    if skill.scope not in SCOPE_SKILLS.get(task.scope, ()):
        return False
    if skill.scope == SkillScope.DEPARTMENT and (skill.department is None or skill.department.deleted):
        return False  # 無効にした部門のものは新しく使わない（authorization.md §9）
    if task.scope == TaskScope.DEPARTMENT and skill.scope == SkillScope.DEPARTMENT:
        return skill.department_id == task.department_id
    return True


def connector_allowed(task: TaskLike, connector: Connector, *, personal: bool = True) -> bool:
    """このタスクの範囲の中にあるConnectorで、今も有効か。`personal` が偽なら、個人のタスクでも本人の個人Connectorを
    含めない（無人で使う設定のないスケジュールのRun。authorization.md §6）"""
    if not connector.in_service():
        return False
    if task.scope == TaskScope.PERSONAL:  # 本人が使えるもの。本人の個人のConnectorも含む（design.md §4.9.7）
        return task.owner is not None and connector.can(task.owner, ConnectorAction.USE, personal=personal)
    if connector.scope not in SCOPE_CONNECTORS.get(task.scope, ()):
        return False
    if connector.scope == ConnectorScope.DEPARTMENT and (connector.department is None or connector.department.deleted):
        return False  # 無効にした部門のものは新しく使わない（authorization.md §9）
    if task.scope == TaskScope.DEPARTMENT and connector.scope == ConnectorScope.DEPARTMENT:
        return connector.department_id == task.department_id
    return True


def needs_reconnect(task: TaskLike, connector: Connector) -> bool:
    """個人のタスクの持ち主の個人のConnectorで、tokenが使えない（未接続・再接続が必要・連携先が無効）もの。
    `/connectors` で接続し直せば使える"""
    return (
        task.scope == TaskScope.PERSONAL
        and connector.is_personal
        and task.owner is not None
        and connector.owner_id == task.owner.pk
        and not connector.deleted
        and not connector.in_service()
    )


def reconnect_message(connector: Connector) -> str:
    return _("個人のConnector「%(name)s」を使えません。「Connector」の画面（/connectors）で接続し直してください") % {
        "name": connector.name
    }


def allowed_skills(task: TaskLike) -> QuerySet[Skill]:
    """範囲の中にあるSkill（`skill_allowed()` と同じ規則のSQL）。編集画面の候補とRunの一覧に使う"""
    if task.scope == TaskScope.PERSONAL:
        return Skill.objects.usable_by(task.owner) if task.owner is not None else Skill.objects.none()
    scopes = SCOPE_SKILLS.get(task.scope, ())
    condition = Q(scope__in=[s for s in scopes if s != SkillScope.DEPARTMENT])
    if SkillScope.DEPARTMENT in scopes:
        department = Q(scope=SkillScope.DEPARTMENT, department__deleted=False)
        if task.scope == TaskScope.DEPARTMENT:
            department &= Q(department_id=task.department_id)
        condition |= department
    return Skill.objects.filter(condition, deleted=False, suspended=False, current_version__isnull=False)


def allowed_connectors(task: TaskLike, *, personal: bool = True) -> QuerySet[Connector]:
    """範囲の中にあるConnector（`connector_allowed()` と同じ規則のSQL）。編集画面の候補とRunの一覧に使う"""
    if task.scope == TaskScope.PERSONAL:
        if task.owner is None:
            return Connector.objects.none()
        return Connector.objects.usable_by(task.owner, personal=personal)
    scopes = SCOPE_CONNECTORS.get(task.scope, ())
    condition = Q(scope__in=[s for s in scopes if s != ConnectorScope.DEPARTMENT])
    if ConnectorScope.DEPARTMENT in scopes:
        department = Q(scope=ConnectorScope.DEPARTMENT, department__deleted=False)
        if task.scope == TaskScope.DEPARTMENT:
            department &= Q(department_id=task.department_id)
        condition |= department
    return Connector.objects.in_service().filter(condition)


def skill_entries(revision: Any) -> list[tuple[str, dict[str, Any]]]:
    """版に登録したSkillの（項目の名前、`{"skill", "version"}`）。`revision` は版か版の中身の辞書"""
    skills = revision["skills"] if isinstance(revision, dict) else revision.skills
    return [("skills", entry) for entry in skills]


def placeholders(template: str) -> list[str]:
    return list(dict.fromkeys(PLACEHOLDER_RE.findall(template)))


def load_skills(entries: list[dict[str, Any]]) -> dict[str, tuple[Skill, SkillVersion | None]]:
    """版に登録したSkill（IDごと。削除されたものも含む）と、固定した版"""
    skills = {
        s.uid: s
        for s in Skill.objects.filter(uid__in=[e["skill"] for e in entries]).select_related(
            "owner", "department", "current_version"
        )
    }
    versions = {
        (v.skill_id, v.number): v
        for v in SkillVersion.objects.filter(skill__in=skills.values(), number__in=[e["version"] for e in entries])
        .select_related("skill")
        .prefetch_related("assets__resource_version")
    }
    return {
        uid: (skill, versions.get((skill.pk, entry["version"])))
        for entry in entries
        if (skill := skills.get(uid := entry["skill"])) is not None
    }


def load_connectors(uids: list[str]) -> dict[str, Connector]:
    connectors = Connector.objects.filter(uid__in=uids).select_related("connection", "current_version", "department")
    return {c.uid: c for c in connectors}


class Errors(dict[str, list[str]]):
    """項目ごとの誤り"""

    def add(self, field: str, message: str) -> None:
        self.setdefault(field, []).append(message)


def content_errors(task: TaskLike, content: dict[str, Any]) -> dict[str, list[str]]:
    """版の中身を、タスクの範囲と今のSkill・Connector・モデル設定で確かめる。項目ごとの誤り（なければ空）"""
    errors = Errors()
    _check_connectors(task, content, errors)
    skills = load_skills([entry for _field, entry in skill_entries(content)])
    _check_skills(task, content, skills, errors)
    _check_model(content, skills, errors)
    _check_notification(task, content, errors)
    _check_interaction(task, content, errors)
    names = {i["name"] for i in content["inputs"]}
    if unknown := [name for name in placeholders(content["prompt_template"]) if name not in names]:
        errors.add(
            "prompt_template", _("入力の項目にない名前を使っています：%(names)s") % {"names": "、".join(unknown)}
        )
    return errors


def _check_connectors(task: TaskLike, content: dict[str, Any], errors: Errors) -> None:
    sensitive = content["handles_sensitive_data"]
    connectors = load_connectors(content["connectors"])
    for uid in content["connectors"]:
        connector = connectors.get(uid)
        if connector is None or connector.deleted:
            errors.add("connectors", _("登録したConnectorが削除されました"))
        elif needs_reconnect(task, connector):
            errors.add("connectors", reconnect_message(connector))
        elif not connector_allowed(task, connector):
            errors.add("connectors", _("Connector「%(name)s」は、このタスクでは使えません") % {"name": connector.name})
        elif connector.current_version is not None and connector.current_version.is_sensitive and not sensitive:
            errors.add(
                "connectors",
                _("Connector「%(name)s」は機密なので、個人情報・機密情報を扱うタスクにしてください")
                % {"name": connector.name},
            )


def _check_skills(
    task: TaskLike, content: dict[str, Any], skills: dict[str, tuple[Skill, SkillVersion | None]], errors: Errors
) -> None:
    schemas = 0
    for field, entry in skill_entries(content):
        skill, version = skills.get(entry["skill"], (None, None))
        if skill is None or skill.deleted:
            errors.add(field, _("登録したSkillが削除されました"))
        elif version is None:
            errors.add(
                field,
                _("Skill「%(name)s」に版%(number)sはありません") % {"name": skill.name, "number": entry["version"]},
            )
        elif not skill_allowed(task, skill):
            errors.add(field, _("Skill「%(name)s」は、このタスクでは使えません") % {"name": skill.name})
        else:
            schemas += 1 if version.output_schema else 0
            _check_sensitive(skill, version, content, errors, field=field)
    if schemas > 1 and not content["output_schema"]:
        errors.add(
            "output_schema", _("業務結果の形を決めているSkillが複数あります。タスクの業務結果のSchemaを決めてください")
        )


def _check_sensitive(
    skill: Skill, version: SkillVersion, content: dict[str, Any], errors: Errors, *, field: str
) -> None:
    if not content["handles_sensitive_data"] and skill_connectors.is_sensitive(version):
        errors.add(
            field,
            _("Skill「%(name)s」は機密なので、個人情報・機密情報を扱うタスクにしてください") % {"name": skill.name},
        )


def _check_notification(task: TaskLike, content: dict[str, Any], errors: Errors) -> None:
    """結果の通知の出口が、タスクの範囲で使えて、機密の区分に合うか（authorization.md §5.4・§7）"""
    destination: Destination | None = content["destination"]
    if content["notification_instructions"] and (
        destination is None
        or NotifyEvent.COMPLETED not in content["notify_events"]
        or content["notify_content"] == NotifyContent.STATUS
    ):
        # 通知の書き方で決めた文章とファイルは、完了の通知の業務結果と一緒に送る（design.md §4.3）
        errors.add(
            "notification_instructions",
            _(
                "通知の書き方を使うには、通知先と完了（run.completed）の通知を選び、通知の内容に業務結果を"
                "含めてください"
            ),
        )
    if destination is None:
        if content["notify_events"]:
            errors.add("destination", _("通知するイベントを選んだときは、通知先を選んでください"))
        return
    if destination.is_channel:
        errors.add("destination", _("対話の出口（チャネル）は、結果の通知先には選べません。対話の出口に選んでください"))
        return
    if not content["notify_events"]:
        errors.add("notify_events", _("通知するイベントを選んでください"))
    if problem := destination.problem_for(task, sensitive=content["handles_sensitive_data"]):
        errors.add(
            "destination",
            _("通知先「%(name)s」は使えません（%(reason)s）") % {"name": destination.name, "reason": problem},
        )


def _check_interaction(task: TaskLike, content: dict[str, Any], errors: Errors) -> None:
    """対話の出口が、対話の出口の種類で、タスクの範囲で使えて、機密の区分に合うか（design.md §4.6）"""
    destination: Destination | None = content["interaction_destination"]
    if destination is None:
        return
    if not destination.is_channel:
        errors.add("interaction_destination", _("対話の出口には、Slack等のチャネルの出口を選んでください"))
        return
    if problem := destination.problem_for(task, sensitive=content["handles_sensitive_data"]):
        errors.add(
            "interaction_destination",
            _("対話の出口「%(name)s」は使えません（%(reason)s）") % {"name": destination.name, "reason": problem},
        )


def notifies_failure(revision: Any) -> bool:
    """失敗を知らせる先がある（Webhookで起動するタスクに必須。design.md §4.2）。`run.failed` を含む結果の通知か、
    対話の出口（失敗をスレッドへ報告する。design.md §4.6）。`revision` は版か版の中身の辞書"""
    if isinstance(revision, dict):
        return revision.get("interaction_destination") is not None or (
            revision["destination"] is not None and NotifyEvent.FAILED in revision["notify_events"]
        )
    return revision.interaction_destination_id is not None or (
        revision.destination_id is not None and NotifyEvent.FAILED in revision.notify_events
    )


def _check_model(content: dict[str, Any], skills: dict[str, tuple[Skill, SkillVersion | None]], errors: Errors) -> None:
    profile = content["model_profile"]
    version = profile.current_version
    if profile.deleted or not profile.is_active or version is None:
        errors.add("model_profile", _("このモデル設定は使えません"))
        return
    if content["handles_sensitive_data"] and not version.is_local:
        errors.add("model_profile", _("個人情報や機密情報を扱うタスクでは、ローカルLLMのモデルを選んでください"))
    if content["effort"] and content["effort"] not in version.effort_values:
        errors.add("effort", _("このモデルが受け付けるeffortの値から選んでください"))
    schema = content["output_schema"] or any(v is not None and v.output_schema for _s, v in skills.values())
    if schema and not version.supports_tools:
        # 業務結果は submit_result で確定するので、Toolを使えないモデルでは確定できない（harness.md §10.5）
        errors.add("model_profile", _("業務結果のSchemaがあるタスクには、Toolを使えるモデルを選んでください"))
    elif content["notification_instructions"] and not version.supports_tools:
        errors.add("model_profile", _("通知の書き方を決めたタスクには、Toolを使えるモデルを選んでください"))


# --- 実行するとき ---


def task_problem(task, *, allow_suspended: bool = False) -> str:
    """タスクのRunを続けられない理由（停止・削除）。なければ空文字。修正チャットのRunは停止中かを見ない
    （`allow_suspended`。出口へ送らないので、本番の受付を止めたまま直せる。design.md §11.11）"""
    if task is None or task.deleted:
        return _("タスクが削除されました")
    if task.suspended and not allow_suspended:
        return _("タスクが停止されました")
    if task.scope == TaskScope.DEPARTMENT and (task.department is None or task.department.deleted):
        return _("タスクの部門が無効にされました")  # 無効にした部門のタスクは起動しない（authorization.md §9）
    if task.scope == TaskScope.PERSONAL and (task.owner is None or not task.owner.is_active):
        return _("タスクの持ち主のアカウントが無効です")
    return ""


def skill_problem(task, skill: Skill | None, version: Any, *, sensitive: bool) -> str:
    """タスクのRunがこのSkillを今も選べない理由（選べれば空文字）。宣言したConnectorは見ない"""
    if skill is None or skill.deleted:
        return _("削除されました")
    if skill.suspended:
        return _("停止中です")
    if not skill_allowed(task, skill):
        return _("このタスクでは使えなくなりました")
    if version is not None and version.is_sensitive and not sensitive:
        return _("機密のSkillは、個人情報・機密情報を扱うタスクでだけ使えます")
    return ""


def connector_permitted(task, connector: Connector, *, allow_suspended: bool = False, personal: bool = True) -> bool:
    """タスクのRunがこのConnectorを今使えるか：今も有効で、タスクの範囲の中にある。修正チャットのRunは停止中かを
    見ない（`allow_suspended`。task_problem() と同じ）。`personal` は connector_allowed() と同じ"""
    return task_problem(task, allow_suspended=allow_suspended) == "" and connector_allowed(
        task, connector, personal=personal
    )


# --- チャットから起動したRun（authorization.md §6） ---


def launcher_inactive(user) -> str:
    """起動した人が今は無効なら理由。Workerでは、確かめ直すたびにDBから読んだユーザーを渡す"""
    return "" if user is not None and user.is_active else _("起動した人のアカウントが無効です")


def launcher_scope_problem(user, run: Any) -> str:
    """起動した人が、Runを実行したときのタスクの範囲と部門のタスクを、今もチャットから起動できる立場か（印・停止は
    見ない。印を外しても起動済みのRunは止めない）。できなければ理由"""
    if reason := launcher_inactive(user):
        return reason
    if run.task_scope == TaskScope.PERSONAL:
        allowed = run.owner_id == user.pk
    elif run.task_scope == TaskScope.DEPARTMENT:
        allowed = Department.objects.joined_by(user).filter(
            pk=run.task_department_id
        ).exists() or run.task_department_id in manageable_department_ids(user)
    else:
        allowed = run.task_scope == TaskScope.COMPANY
    return "" if allowed else _("起動した人がこのタスクを起動できる部門から外れました")


def fixer_problem(user, task) -> str:
    """修正チャットでタスクを動かす・直す人が、今もそのタスクを管理できるか（authorization.md §6）。Workerでは、
    確かめ直すたびにDBから読んだユーザーとタスクを渡す。できなければ理由"""
    if user is None or not user.is_active:
        return _("修正チャットの持ち主のアカウントが無効です")
    if task is None or not task.can(user, TaskAction.MANAGE):
        return _("修正チャットの持ち主がこのタスクを管理できなくなりました")
    return ""


def launcher_skill_problem(user, skill: Skill) -> str:
    """起動した人がこのSkillを今は使えない理由（使えれば空文字）"""
    return "" if skill.can(user, SkillAction.USE) else _("起動した人がこのSkillを使えません")


def launcher_connector_permitted(user, connector: Connector) -> bool:
    """個人のConnectorは、個人のタスクを本人が起動したときだけここまで来る（範囲の判定が先に外すので）"""
    return connector.can(user, ConnectorAction.USE, personal=True)
