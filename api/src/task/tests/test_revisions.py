"""タスクの版の中身と差分のAPI（design.md §11.9）"""

import pytest

from connector.factories import ConnectorFactory
from llm.factories import ModelProfileFactory
from skill.factories import SkillFactory, SkillVersionFactory
from skill.models import SkillScope
from task.factories import TaskDefinitionFactory
from task.models import REVISION_FIELDS, TaskDefinition

pytestmark = pytest.mark.django_db

VENDOR = {
    "name": "vendor",
    "label": "取引先",
    "type": "string",
    "required": True,
    "description": "",
    "choices": [],
    "max_length": 200,
}


@pytest.fixture(name="task")
def fixture_task(app_user) -> TaskDefinition:
    return TaskDefinitionFactory.create(created_by=app_user, revision__prompt_template="1行目\n2行目\n3行目")


def _revise(task: TaskDefinition, **fields):
    current = task.current_revision
    assert current is not None
    content = {name: getattr(current, name) for name in REVISION_FIELDS} | fields
    return task.revise(actor=task.created_by, expected_version=current.number, **content)


def _get(api_client, task: TaskDefinition, number: int, **params):
    api_client.force_login(task.created_by)
    return api_client.get(f"/api/app/v1/tasks/{task.uid}/revisions/{number}/", params)


def _changes(data) -> dict[str, dict]:
    return {change["field"]: change for change in data["changes"]}


def test_first_revision_has_contents_and_no_changes(api_client, task):
    data = _get(api_client, task, 1).json()
    assert (data["base"], data["changes"]) == (None, [])
    contents = {c["field"]: c for c in data["contents"]}
    assert list(contents) == list(REVISION_FIELDS)
    assert contents["prompt_template"] == {
        "field": "prompt_template",
        "is_text": True,
        "values": ["1行目\n2行目\n3行目"],
    }
    assert contents["model_profile"]["values"] == [task.current_revision.model_profile.name]
    assert contents["destination"]["values"] == []


def test_changes_from_the_previous_revision(api_client, task):
    skill = SkillFactory.create(scope=SkillScope.COMPANY, name="請求書の確認", owner=None)
    SkillVersionFactory.create(skill=skill)
    model = ModelProfileFactory.create(name="別のモデル")
    old_model = task.current_revision.model_profile.name
    _revise(
        task,
        prompt_template="1行目\n直した2行目\n3行目",
        skills=[{"skill": skill.uid, "version": 1}],
        inputs=[VENDOR],
        output_schema={"type": "object"},
        handles_sensitive_data=True,
        model_profile=model,
    )
    data = _get(api_client, task, 2).json()
    assert data["base"] == 1
    changes = _changes(data)
    assert set(changes) == {
        "prompt_template",
        "skills",
        "inputs",
        "output_schema",
        "handles_sensitive_data",
        "model_profile",
    }
    assert changes["prompt_template"]["lines"][1:] == [" 1行目", "-2行目", "+直した2行目", " 3行目"]
    assert (changes["skills"]["before"], changes["skills"]["after"]) == ([], ["請求書の確認 版 1"])
    assert changes["inputs"]["after"] == ["取引先（vendor）：文字・必須・200文字まで"]
    assert '+  "type": "object"' in changes["output_schema"]["lines"]
    assert (changes["handles_sensitive_data"]["before"], changes["handles_sensitive_data"]["after"]) == (
        ["いいえ"],
        ["はい"],
    )
    assert (changes["model_profile"]["before"], changes["model_profile"]["after"]) == ([old_model], ["別のモデル"])
    assert data["skills_info"] == [{"id": skill.uid, "name": "請求書の確認", "deleted": False}]


def test_base_can_be_any_revision(api_client, task):
    _revise(task, description="説明2")
    _revise(task, description="説明3")
    data = _get(api_client, task, 1, base=3).json()
    assert data["base"] == 3
    assert _changes(data)["description"]["lines"][1:] == ["-説明3"]
    assert _get(api_client, task, 1, base=1).json()["changes"] == []
    assert _get(api_client, task, 1, base=9).status_code == 404
    assert _get(api_client, task, 1, base="x").status_code == 400


def test_deleted_and_reordered_connectors(api_client, task):
    """消したものはそのことを添えて出す。外れた値・加わった値だけを出し、並びだけの変更は全体を出す"""
    one, two = ConnectorFactory.create(name="会計"), ConnectorFactory.create(name="販売")
    _revise(task, connectors=[one.uid, two.uid])
    _revise(task, connectors=[two.uid, one.uid])
    _revise(task, connectors=[two.uid])
    one.deleted = True
    one.save()
    reordered = _changes(_get(api_client, task, 3).json())["connectors"]
    assert (reordered["before"], reordered["after"]) == (["会計（削除済み）", "販売"], ["販売", "会計（削除済み）"])
    removed = _changes(_get(api_client, task, 4).json())["connectors"]
    assert (removed["before"], removed["after"]) == (["会計（削除済み）"], [])


def test_only_managers_can_read_a_revision(api_client, task, other_user):
    api_client.force_login(other_user)
    assert api_client.get(f"/api/app/v1/tasks/{task.uid}/revisions/1/").status_code == 404
