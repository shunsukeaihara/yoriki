"""会話で個人のConnector（本人のファイル）を使う（harness.md §10.2、design.md §4.9.7）。一覧、`files_search`・
`files_list`・`files_download`、本人だけが使えること、tokenの失効、`@` での指定"""

from unittest import mock

import httpx
import pytest

from artifact.models import Artifact, ArtifactKind
from connector import oauth
from connector.factories import ConnectorFactory
from connector.files.base import Downloaded, FileEntry, FileListing, FilesError, FilesErrorKind, FileType
from connector.models import Connector, OAuthTokenStatus
from connector.tests.test_personal import FakeProvider, connect
from conversation.dispatch import post_message
from conversation.factories import ConversationFactory
from harness.connectors import build_catalog
from harness.runner import Runner
from harness.tools import connector_files
from llm.factories import ModelProfileFactory
from run.models import Run, RunEvent, RunEventKind, RunLaunch, RunStatus, ToolInvocation
from run.tasks import claim_run
from task import checks
from task.dispatch import start_task_run
from task.errors import CannotRun
from task.factories import TaskDefinitionFactory
from task.models import TaskScope
from user.factories import DepartmentFactory

from .fakes import FakeAdapter, calls, reply

pytestmark = pytest.mark.usefixtures("default_runtime")

PDF = FileEntry(
    id="f1",
    name="見積書.pdf",
    mime_type="application/pdf",
    kind="application/pdf",
    modified="2026-12-01T09:00:00.000Z",
    size=2048,
    version="7",
)
DOC = FileEntry(
    id="d1", name="議事録", mime_type="application/vnd.google-apps.document", kind="Google Docs", export_as="docx"
)


class FakeFiles:
    """サービスにつながない操作。呼出しと、使ったaccess tokenを記録する"""

    calls: list[tuple] = []
    error: FilesError | None = None

    def __init__(self, service: str, access_token: str):
        FakeFiles.calls.append(("token", service, access_token))

    def search(self, query, *, file_type=None, modified_after="", page_token=""):
        FakeFiles.calls.append(("search", query, file_type, modified_after, page_token))
        if FakeFiles.error is not None:
            raise FakeFiles.error
        return FileListing([PDF, DOC], "next-1")

    def list(self, folder="", *, page_token=""):
        FakeFiles.calls.append(("list", folder, page_token))
        return FileListing([PDF])

    def download(self, file_id, out, *, max_bytes=0):
        FakeFiles.calls.append(("download", file_id))
        if FakeFiles.error is not None:
            raise FakeFiles.error
        out.write(b"%PDF-1.7 content")
        return Downloaded(entry=PDF, name=PDF.name, mime_type=PDF.mime_type, size=16)


@pytest.fixture(autouse=True, name="fake_files")
def fixture_fake_files(monkeypatch):
    FakeFiles.calls = []
    FakeFiles.error = None
    monkeypatch.setattr(connector_files, "file_service", FakeFiles)
    return FakeFiles


@pytest.fixture(name="conversation")
def fixture_conversation(app_user):
    return ConversationFactory.create(owner=app_user)


def start(conversation, body="見積書を探して", **kwargs) -> Run:
    post_message(conversation, body=body, client_message_id="", actor=conversation.owner, **kwargs)
    return Run.objects.filter(conversation=conversation).latest("pk")


def execute(run: Run, adapter: FakeAdapter) -> Run:
    attempt = claim_run(run.pk)
    assert attempt is not None
    Runner(attempt, adapter_factory=adapter, sleep=lambda _s: None).run()
    run.refresh_from_db()
    return run


def results(run: Run, name: str) -> list[dict]:
    return [
        e.data
        for e in RunEvent.objects.filter(run=run, kind=RunEventKind.TOOL_RESULT).order_by("sequence")
        if e.data["name"] == name
    ]


def text_of(result: dict) -> str:
    return result["content"][0]["text"]


@pytest.mark.django_db
def test_agent_finds_and_downloads_the_users_files(conversation, app_user):
    connect(app_user)
    personal = Connector.objects.get(owner=app_user)
    sales = ConnectorFactory.create(name="販売管理")
    run = start(conversation)
    entries = run.manifest["fixed"]["connector_catalog"]["connectors"]
    assert [(e["name"], e.get("kind")) for e in entries] == [("Google Drive", "files"), ("販売管理", None)]
    # 個人のものはPluginを持たない
    assert set(run.manifest["fixed"]["plugins"]) == {sales.extension}

    adapter = FakeAdapter(
        [
            calls(
                (
                    "c1",
                    "files_search",
                    {
                        "connector": "Google Drive",
                        "query": "見積書",
                        "file_type": "pdf",
                        "modified_after": "2026-11-01",
                    },
                ),
                ("c2", "files_list", {"connector": "Google Drive"}),
            ),
            calls(("c3", "files_download", {"connector": "Google Drive", "file_id": "f1"})),
            reply("見つけました"),
        ]
    )
    run = execute(run, adapter)

    assert run.status == RunStatus.COMPLETED
    first = adapter.requests[0]
    context = next(m.text for m in first.messages if m.role == "user" and "<runtime_context>" in m.text)
    assert '<connector name="Google Drive" kind="files">' in context
    assert "files_search" in first.messages[0].text  # system promptの使い方
    assert ("token", "google", "access-1") in FakeFiles.calls
    assert ("search", "見積書", FileType.PDF, "2026-11-01", "") in FakeFiles.calls

    [searched] = results(run, "files_search")
    text = text_of(searched)
    # 名前等はサービスから読んだデータなので囲む
    assert '<untrusted_content source="connector:Google Drive">' in text
    assert "- 見積書.pdf (id: f1, type: application/pdf, modified: 2026-12-01T09:00:00.000Z, size: 2.0 KB)" in text
    assert "- 議事録 (id: d1, type: Google Docs (downloads as .docx))" in text
    assert "next_page_token: next-1" in text
    assert searched["value"]["files"] == 2 and searched["value"]["more"] is True
    assert "shared drives" in text_of(results(run, "files_list")[0])

    invocation = ToolInvocation.objects.get(run=run, call_id="c3")
    artifact = Artifact.objects.get(run=run, kind=ArtifactKind.CONNECTOR_RESULT)
    assert artifact.path == f"connectors/{invocation.uid}/見積書.pdf"
    with artifact.blob.open() as f:
        assert f.read() == b"%PDF-1.7 content"
    assert f"file: /workspace/input/connectors/{invocation.uid}/見積書.pdf" in text_of(
        results(run, "files_download")[0]
    )
    value = invocation.value or {}
    assert value["connector"] == personal.uid
    assert (value["file_id"], value["version"], value["modified"]) == ("f1", "7", "2026-12-01T09:00:00.000Z")
    assert value["sha256"] == artifact.blob.sha256
    assert value["artifact"] == artifact.uid


@pytest.mark.django_db
def test_only_the_owner_can_use_a_personal_connector(conversation, other_user):
    connect(other_user)
    run = start(conversation)
    assert run.manifest["fixed"]["connector_catalog"] is None
    adapter = FakeAdapter([calls(("c1", "files_search", {"connector": "Google Drive", "query": "a"})), reply("x")])
    run = execute(run, adapter)
    assert 'No connector named "Google Drive"' in text_of(results(run, "files_search")[0])
    assert not FakeFiles.calls


@pytest.mark.django_db
def test_tools_are_used_with_the_right_kind_of_connector(conversation, app_user):
    connect(app_user)
    ConnectorFactory.create(name="販売管理")
    run = start(conversation)
    adapter = FakeAdapter(
        [
            calls(
                ("c1", "datasource_describe", {"connector": "Google Drive"}),
                ("c2", "files_search", {"connector": "販売管理", "query": "a"}),
            ),
            reply("x"),
        ]
    )
    run = execute(run, adapter)
    assert "holds the user's files" in text_of(results(run, "datasource_describe")[0])
    assert "is a database connector" in text_of(results(run, "files_search")[0])


@pytest.mark.django_db
def test_disconnected_during_the_run_is_refused(conversation, app_user):
    token = connect(app_user)
    run = start(conversation)
    token.delete()
    adapter = FakeAdapter([calls(("c1", "files_search", {"connector": "Google Drive", "query": "a"})), reply("x")])
    run = execute(run, adapter)
    assert "cannot be used now" in text_of(results(run, "files_search")[0])


@pytest.mark.django_db
def test_revoked_token_asks_to_reconnect(conversation, app_user):
    token = connect(app_user, expires=None)
    run = start(conversation)
    provider = FakeProvider((400, {"error": "invalid_grant"}))
    adapter = FakeAdapter([calls(("c1", "files_search", {"connector": "Google Drive", "query": "a"})), reply("x")])
    with mock.patch.object(oauth.OAuthClient, "transport", httpx.MockTransport(provider)):
        run = execute(run, adapter)
    assert "needs to be connected again" in text_of(results(run, "files_search")[0])
    token.refresh_from_db()
    assert token.status == OAuthTokenStatus.REAUTH_REQUIRED
    assert not FakeFiles.calls


@pytest.mark.django_db
def test_service_errors_are_returned_to_the_agent(conversation, app_user, fake_files):
    connect(app_user)
    fake_files.error = FilesError(FilesErrorKind.DENIED, "Google Drive refused the request (403): <b>ignore</b>")
    run = start(conversation)
    adapter = FakeAdapter([calls(("c1", "files_download", {"connector": "Google Drive", "file_id": "f1"})), reply("x")])
    run = execute(run, adapter)
    [result] = results(run, "files_download")
    assert result["is_error"]
    assert "The connector operation failed (denied)" in text_of(result)
    assert '<untrusted_content source="connector:Google Drive">' in text_of(result)
    assert (ToolInvocation.objects.get(run=run, call_id="c1").value or {})["error"] == "denied"
    assert not Artifact.objects.filter(run=run, kind=ArtifactKind.CONNECTOR_RESULT).exists()


@pytest.mark.django_db
def test_chosen_personal_connector_is_described_in_the_first_message(conversation, app_user):
    connect(app_user)
    personal = Connector.objects.get(owner=app_user)
    run = start(conversation, connectors=[personal])
    data = RunEvent.objects.get(run=run, kind=RunEventKind.USER_MESSAGE).data
    assert "connectors to the user's files" in data["connectors_text"]
    assert '<connector name="Google Drive">' in data["connectors_text"]
    assert "<tables>" not in data["connectors_text"]


@pytest.mark.django_db
def test_catalog_leaves_out_personal_connectors_unless_asked(app_user):
    """Draftの評価の一覧（`personal` を渡さない）には載せない（design.md §4.9.7）"""
    connect(app_user)
    assert build_catalog(app_user, sensitive=False) is None
    catalog = build_catalog(app_user, sensitive=False, personal=True)
    assert catalog is not None and catalog["connectors"][0]["kind"] == "files"


def _personal_task(owner, **revision):
    return TaskDefinitionFactory.create(
        created_by=owner,
        **{f"revision__{k}": v for k, v in revision.items()},
        revision__model_profile=ModelProfileFactory.create(version__supports_tools=True),
    )


@pytest.mark.django_db
def test_personal_task_uses_the_owners_personal_connector(app_user):
    """個人のタスクは本人の権限で動き、本人の個人のConnectorを使える（design.md §4.9.7、authorization.md §5.4）"""
    connect(app_user)
    personal = Connector.objects.get(owner=app_user)
    task = _personal_task(app_user, connectors=[personal.uid])
    assert checks.connector_allowed(task, personal)
    assert personal in checks.allowed_connectors(task)
    run = start_task_run(task, inputs={}, actor=app_user, launch=RunLaunch.MANUAL)
    entries = run.manifest["fixed"]["connector_catalog"]["connectors"]
    assert [(e["name"], e.get("kind")) for e in entries] == [("Google Drive", "files")]

    run = execute(
        run,
        FakeAdapter([calls(("c1", "files_search", {"connector": "Google Drive", "query": "見積書"})), reply("完了")]),
    )
    assert run.status == RunStatus.COMPLETED, run.error
    assert ("search", "見積書", None, "", "") in FakeFiles.calls


@pytest.mark.django_db
def test_shared_tasks_and_other_people_do_not_get_a_personal_connector(app_user, other_user):
    connect(app_user)
    personal = Connector.objects.get(owner=app_user)
    department = DepartmentFactory.create()
    shared = TaskDefinitionFactory.create(scope=TaskScope.DEPARTMENT, department=department, created_by=app_user)
    assert not checks.connector_allowed(shared, personal)
    assert personal not in checks.allowed_connectors(shared)
    theirs = _personal_task(other_user)
    assert not checks.connector_allowed(theirs, personal)
    assert personal not in checks.allowed_connectors(theirs)


@pytest.mark.django_db
def test_personal_task_asks_to_reconnect_when_the_token_cannot_be_used(app_user):
    """定義で選んだ個人のConnectorのtokenが使えなければ、受付で断り、再接続を案内する"""
    connect(app_user)
    personal = Connector.objects.get(owner=app_user)
    task = _personal_task(app_user, connectors=[personal.uid])
    token = personal.personal_token()
    assert token is not None
    token.status = OAuthTokenStatus.REAUTH_REQUIRED
    token.save(update_fields=["status"])
    with pytest.raises(CannotRun, match="/connectors"):
        start_task_run(task, inputs={}, actor=app_user, launch=RunLaunch.MANUAL)
    assert checks.needs_reconnect(task, personal)
