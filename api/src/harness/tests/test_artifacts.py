"""成果物の回収と、モデルに見せる添付の一覧のテスト。Dockerは使わない"""

import hashlib
import io
import tarfile
from types import SimpleNamespace
from typing import cast

import pytest

from artifact.models import Artifact, BlobObject
from artifact.storage import get_storage
from harness.context import build_messages
from harness.sandbox import MAX_OUTPUT_FILES, SandboxSession, collect_outputs
from run.factories import RunFactory
from run.models import ExecutionAttempt, RunEvent, RunEventKind

# 回収は別のスレッドで動き、DBに触らないので、keyの接頭辞は呼び出し側で決めて渡す
PREFIX = "blobs/test/"


def archive(entries: list[tuple[str, bytes | None, str]]) -> io.BytesIO:
    """(名前, 中身, 種類) のtar。種類は file・dir・symlink"""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif kind == "symlink":
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                tar.addfile(info)
            else:
                info.size = len(data or b"")
                tar.addfile(info, io.BytesIO(data or b""))
    buffer.seek(0)
    return buffer


def test_collects_only_regular_visible_files_in_output(tmp_path):
    tar = archive(
        [
            ("work/a.txt", b"work", "file"),
            ("output/", None, "dir"),
            ("output/結果.csv", b"result", "file"),
            ("output/sub/b.txt", b"b", "file"),
            ("output/.cache/x", b"hidden", "file"),
            ("output/link", None, "symlink"),
            ("output/../escape.txt", b"x", "file"),
        ]
    )
    collected = collect_outputs(tar, get_storage(), {}, key_prefix=PREFIX)
    assert [(c.path, c.stored.size) for c in collected] == [("結果.csv", 6), ("sub/b.txt", 1)]
    with get_storage().open_read(collected[0].stored.key) as f:
        assert f.read() == b"result"


def test_unchanged_files_are_not_collected_again():
    tar = archive([("output/a.txt", b"same", "file"), ("output/b.txt", b"new", "file")])
    known = {"a.txt": hashlib.sha256(b"same").hexdigest(), "b.txt": hashlib.sha256(b"old").hexdigest()}
    present: dict[str, str] = {}
    assert [c.path for c in collect_outputs(tar, get_storage(), known, present, key_prefix=PREFIX)] == ["b.txt"]
    # 回収し直さなかったファイルも、今あるファイルとして中身を記録する（業務結果のファイルの確認に使う）
    assert present == {"a.txt": known["a.txt"], "b.txt": hashlib.sha256(b"new").hexdigest()}


def test_number_of_files_is_limited():
    tar = archive([(f"output/{i}.txt", b"x", "file") for i in range(MAX_OUTPUT_FILES + 5)])
    present: dict[str, str] = {}
    assert len(collect_outputs(tar, get_storage(), {}, present, key_prefix=PREFIX)) == MAX_OUTPUT_FILES
    # 上限を超えた分は、今あるファイルにも入れない（業務結果が指していれば、完了の前の確認で欠けているとわかる）
    assert len(present) == MAX_OUTPUT_FILES


@pytest.mark.django_db
def test_model_sees_the_attachment_list():
    run = RunFactory.create()
    attachments = [
        {
            "id": "a",
            "name": "請求書.pdf",
            "path": "/workspace/input/請求書.pdf",
            "size": 2048,
            "content_type": "application/pdf",
        }
    ]
    RunEvent.record(run, RunEventKind.USER_MESSAGE, {"text": "取り込んで", "attachments": attachments})
    [message] = build_messages(run, RunEvent.objects.filter(run=run).order_by("sequence"))
    assert message.text == (
        "取り込んで\n\n<attachments>\nThe user attached these files (read-only):\n"
        "- /workspace/input/請求書.pdf (application/pdf, 2.0 KB)\n</attachments>"
    )
    RunEvent.record(run, RunEventKind.USER_MESSAGE, {"text": "集計も", "earlier_attachments": attachments})
    second = build_messages(run, RunEvent.objects.filter(run=run).order_by("sequence"))[1]
    assert second.text.startswith('集計も\n\n<attachments scope="earlier">\nFiles attached earlier')
    assert "- /workspace/input/請求書.pdf" in second.text


@pytest.mark.django_db
def test_deleted_outputs_are_not_known():
    """削除した成果物は既知にしない（同じ中身のファイルを回収し直し、業務結果のファイルの確認で見つかるように）"""
    run = RunFactory.create()
    kept = Artifact.create_output(run, "a.txt", BlobObject.put(io.BytesIO(b"a")))
    removed = Artifact.create_output(run, "b.txt", BlobObject.put(io.BytesIO(b"b")))
    Artifact.objects.filter(pk=removed.pk).update(deleted=True)
    session = SandboxSession(run, cast(ExecutionAttempt, SimpleNamespace(number=1)))
    assert session._known_outputs() == {"a.txt": kept.sha256}
