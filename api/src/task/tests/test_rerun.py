"""本番の実行の再実行（design.md §11.9、authorization.md §6）。終わった実行の入力を引き継ぎ、タスクの今の版で新しい
手動実行を始める"""

import json
from datetime import UTC, datetime

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from delivery.factories import DestinationFactory
from llm.factories import LLMConnectionFactory, ModelProfileFactory
from llm.models import ProviderKind
from run.models import Run, RunLaunch, RunStatus
from task.dispatch import (
    NO_RESPONDER_NOTE,
    RERUN_SCHEDULE_NOTE,
    SCHEDULE_NOTE,
    WEBHOOK_NOTE,
    start_task_run,
)
from task.factories import TaskDefinitionFactory
from task.inputs import InputFile
from task.models import REVISION_FIELDS, TaskScope
from user.factories import DepartmentFactory, UserFactory, grant
from user.models import system_user
from utils.permissions import AppPermission

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("default_runtime")]

INPUTS = [{"name": "vendor", "label": "取引先", "type": "string", "required": True}]
FILE_INPUTS = [*INPUTS, {"name": "invoice", "label": "請求書", "type": "file", "required": True}]


@pytest.fixture(name="manager")
def fixture_manager():
    """全社のタスクを管理する人"""
    return grant(UserFactory.create(), AppPermission.MANAGE_COMPANY_TASKS)


def _task(manager, name="請求書チェック", **revision):
    revision.setdefault("prompt_template", "{{ inputs.vendor }} の請求書を確認してください。")
    revision.setdefault("inputs", INPUTS)
    revision.setdefault("model_profile", ModelProfileFactory.create(version__supports_tools=True))
    return TaskDefinitionFactory.create(
        scope=TaskScope.COMPANY,
        created_by=manager,
        name=name,
        **{f"revision__{k}": v for k, v in revision.items()},
    )


def _local_model():
    return ModelProfileFactory.create(
        version__connection=LLMConnectionFactory.create(kind=ProviderKind.LOCAL), version__supports_tools=True
    )


def _revise(task, manager, **changes):
    current = task.current_revision
    content = {name: getattr(current, name) for name in REVISION_FIELDS} | changes
    return task.revise(actor=manager, expected_version=current.number, **content)


def _finish(run: Run, status: RunStatus = RunStatus.COMPLETED) -> Run:
    Run.objects.filter(pk=run.pk).update(status=status)
    run.refresh_from_db()
    return run


def _run(task, actor, launch=RunLaunch.MANUAL, **kwargs) -> Run:
    kwargs.setdefault("inputs", {"vendor": "A商事"})
    return _finish(start_task_run(task, actor=actor, launch=launch, **kwargs))


def _rerun(api_client, user, task, source, inputs=None, *, version=None):
    api_client.force_login(user)
    query = f"from_run={source.uid}" + (f"&version={version}" if version is not None else "")
    return api_client.post(
        f"/api/app/v1/tasks/{task.uid}/run/?{query}", {"inputs": inputs or {"vendor": "A商事"}}, format="json"
    )


def _created(res) -> Run:
    assert res.status_code == 201, res.json()
    return Run.objects.get(uid=res.json()["id"])


def _detail(api_client, user, task, run):
    api_client.force_login(user)
    return api_client.get(f"/api/app/v1/tasks/{task.uid}/runs/{run.uid}/").json()


def _first_text(run: Run) -> str:
    return run.events.get(sequence=2).data["text"]


@pytest.mark.parametrize("status", [RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED])
def test_rerun_starts_a_manual_run_of_the_current_revision(api_client, manager, status):
    destination = DestinationFactory.create(name="経理のZap")
    task = _task(manager, destination=destination, notify_events=["run.completed"])
    source = _finish(_run(task, UserFactory.create(is_superuser=True)), status)
    latest = _revise(task, manager, prompt_template="{{ inputs.vendor }} を直した手順で確認してください。")
    run = _created(_rerun(api_client, manager, task, source, {"vendor": "B物産"}, version=2))
    assert (run.launch, run.owner, run.task_revision) == (RunLaunch.MANUAL, manager, latest)
    assert run.conversation != source.conversation
    assert run.manifest["fixed"]["task"]["inputs"] == {"vendor": "B物産"}
    # 手動実行と同じく、今の版の通知先へ送る
    assert run.destination_revision == destination.current_revision
    assert NO_RESPONDER_NOTE in _first_text(run)
    source.refresh_from_db()
    assert source.status == status
    # 元の実行を記録し、画面からたどれる
    assert _detail(api_client, manager, task, run)["source_run"] == source.uid
    assert _detail(api_client, manager, task, source)["source_run"] == ""


def test_rerun_inherits_the_files(api_client, manager):
    task = _task(manager, inputs=FILE_INPUTS)
    api_client.force_login(manager)
    res = api_client.post(
        f"/api/app/v1/tasks/{task.uid}/run/",
        {"inputs": json.dumps({"vendor": "A商事"}), "invoice": SimpleUploadedFile("請求書.pdf", b"%PDF")},
    )
    source = _finish(_created(res))
    path = source.manifest["fixed"]["task"]["inputs"]["invoice"]
    run = _created(_rerun(api_client, manager, task, source, {"vendor": "A商事", "invoice": path}))
    [original] = source.messages.get(attachments__isnull=False).attachments.all()
    [attachment] = run.messages.get(attachments__isnull=False).attachments.all()
    assert attachment.blob == original.blob
    assert (attachment.run, attachment.conversation) == (run, run.conversation)
    # 元の実行にないパスと、元の実行を指定しない手動実行でのパスは受け付けない
    res = _rerun(api_client, manager, task, source, {"vendor": "A商事", "invoice": "/x.pdf"})
    assert res.status_code == 400
    assert "invoice" in res.json()["inputs"]
    res = api_client.post(
        f"/api/app/v1/tasks/{task.uid}/run/", {"inputs": {"vendor": "A商事", "invoice": path}}, format="json"
    )
    assert res.status_code == 400


def test_rerun_of_a_webhook_run_keeps_the_payload(api_client, manager):
    task = _task(manager)
    files = [InputFile("payload.json", b'{"vendor": "A"}')]
    source = _run(task, system_user(), RunLaunch.WEBHOOK, files=files)
    run = _created(_rerun(api_client, manager, task, source))
    assert [a.name for a in run.messages.get(attachments__isnull=False).attachments.all()] == ["payload.json"]
    assert WEBHOOK_NOTE in _first_text(run)
    # 再実行の再実行にも引き継ぐ
    again = _created(_rerun(api_client, manager, task, _finish(run)))
    assert WEBHOOK_NOTE in _first_text(again)
    assert again.manifest["fixed"]["task"]["source_run"] == run.uid


def test_rerun_of_a_scheduled_run_tells_the_original_time(api_client, manager):
    task = _task(manager)
    due = datetime(2026, 12, 7, 0, 0, tzinfo=UTC)
    source = _run(task, system_user(), RunLaunch.SCHEDULE, scheduled_for=due)
    assert SCHEDULE_NOTE.split("{", maxsplit=1)[0] in _first_text(source)
    run = _created(_rerun(api_client, manager, task, source))
    again = _created(_rerun(api_client, manager, task, _finish(run)))
    for rerun in (run, again):
        assert datetime.fromisoformat(rerun.manifest["fixed"]["task"]["scheduled_for"]) == due
        assert RERUN_SCHEDULE_NOTE.split("{", maxsplit=1)[0] in _first_text(rerun)
        assert "2026-12-07 09:00" in _first_text(rerun)
        assert SCHEDULE_NOTE.split("{", maxsplit=1)[0] not in _first_text(rerun)


def test_rerun_of_a_sensitive_run_is_sensitive(api_client, manager):
    """元の実行が機密なら、今の版が機密でなくても機密として動かし、モデルと出口も機密で確かめる"""
    task = _task(manager, model_profile=_local_model())
    source = _run(task, manager)
    Run.objects.filter(pk=source.pk).update(handles_sensitive_data=True)
    run = _created(_rerun(api_client, manager, task, source))
    assert run.handles_sensitive_data
    assert run.conversation.handles_sensitive_data
    # 機密の結果を送れない出口
    _revise(task, manager, destination=DestinationFactory.create(name="外のZap"), notify_events=["run.completed"])
    res = _rerun(api_client, manager, task, source)
    assert res.status_code == 400
    assert "外のZap" in str(res.json())
    # クラウドのモデル
    cloud = ModelProfileFactory.create(version__supports_tools=True)
    _revise(task, manager, destination=None, notify_events=[], model_profile=cloud)
    res = _rerun(api_client, manager, task, source)
    assert res.status_code == 400
    assert "ローカルLLM" in str(res.json())


def test_rerun_needs_a_finished_production_run(api_client, manager):
    task = _task(manager)
    source = _finish(_run(task, manager), RunStatus.RUNNING)
    assert not _detail(api_client, manager, task, source)["can_rerun"]
    assert _rerun(api_client, manager, task, source).status_code == 400
    fix = _run(task, manager, RunLaunch.FIX, client_request_id="x")
    assert not _detail(api_client, manager, task, fix)["can_rerun"]
    assert _rerun(api_client, manager, task, fix).status_code == 400
    assert Run.objects.count() == 2


def test_rerun_needs_the_logs_and_the_task(api_client, manager):
    task = _task(manager)
    task.set_chat_launchable(True)
    employee = UserFactory.create()
    source = _run(task, employee, RunLaunch.CHAT)
    assert _detail(api_client, manager, task, source)["can_rerun"]
    # チャットから起動しただけの人は、結果だけを見られて、再実行はできない
    detail = _detail(api_client, employee, task, source)
    assert (detail["can_view_logs"], detail["can_rerun"]) == (False, False)
    assert _rerun(api_client, employee, task, source).status_code == 404
    # ほかのタスクの実行
    other = _task(manager, "別のタスク")
    other_source = _run(other, manager)
    assert _rerun(api_client, manager, task, other_source).status_code == 404
    # 元の実行のログを見られない（実行したときの範囲を管理できない）
    Run.objects.filter(pk=source.pk).update(task_scope=TaskScope.DEPARTMENT, task_department=DepartmentFactory.create())
    assert _rerun(api_client, manager, task, source).status_code == 404
    Run.objects.filter(pk=source.pk).update(task_scope=TaskScope.COMPANY, task_department=None)
    # 停止中のタスク
    task.set_suspended(True)
    assert not _detail(api_client, manager, task, source)["can_rerun"]
    assert _rerun(api_client, manager, task, source).status_code == 400


def test_the_source_run_is_hidden_after_it_is_deleted(api_client, manager):
    task = _task(manager)
    source = _run(task, manager)
    run = _created(_rerun(api_client, manager, task, source))
    source.conversation.close(delete=True, actor=manager)
    assert _detail(api_client, manager, task, run)["source_run"] == ""
    assert _rerun(api_client, manager, task, source).status_code == 404
