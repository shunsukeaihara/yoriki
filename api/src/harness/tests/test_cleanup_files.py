"""参照のないファイルの清掃のテスト（design.md §8。`cleanup_objects()` のうち、記録の回収と記録のない実体）"""

import io
import os
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from artifact.factories import ArtifactFactory
from artifact.models import Artifact, ArtifactKind, BlobObject
from artifact.storage import get_storage
from conversation.factories import ConversationFactory, ConversationMessageFactory
from harness.cleanup import cleanup_objects
from resources.factories import ResourceVersionFactory
from resources.models import Resource, ResourceVersion
from run.factories import RunFactory
from runtime.models import EnvironmentRevision, PythonWheel
from skill.factories import SkillDraftFactory
from skill.models import SkillAssetRole, SkillDraftAsset
from utils.fields import generate_uid

pytestmark = pytest.mark.django_db


def days_ago(days: float):
    return timezone.now() - timedelta(days=days)


def stored(blob: BlobObject) -> bool:
    return get_storage().exists(blob.location().key)


def make_attachment(*, days: float, **kwargs) -> Artifact:
    artifact = ArtifactFactory.create(**kwargs)
    Artifact.objects.filter(pk=artifact.pk).update(created=days_ago(days))
    return artifact


def make_resource_version(*, days: float, **kwargs) -> ResourceVersion:
    version = ResourceVersionFactory.create(**kwargs)
    ResourceVersion.objects.filter(pk=version.pk).update(created=days_ago(days))
    return version


def make_wheel(*, days: float) -> PythonWheel:
    blob = BlobObject.put(io.BytesIO(b"wheel"))
    return PythonWheel.objects.create(
        filename=f"pkg-1.0-{blob.uid}.whl",
        name="pkg",
        version="1.0",
        sha256=generate_uid(),
        size=5,
        blob=blob,
        last_used=days_ago(days),
    )


# --- 送らなかった添付 ---


def test_unsent_attachments_are_removed_after_seven_days():
    old = make_attachment(days=8)
    recent = make_attachment(days=6)
    sent = make_attachment(days=8)
    ConversationMessageFactory.create(conversation=sent.conversation).attachments.add(sent)
    named = make_attachment(days=8, path="a.txt")
    output = make_attachment(days=8, kind=ArtifactKind.OUTPUT)

    result = cleanup_objects()

    assert result.attachments == 1
    assert set(Artifact.objects.values_list("pk", flat=True)) == {recent.pk, sent.pk, named.pk, output.pk}
    assert not BlobObject.objects.filter(pk=old.blob_id).exists()
    assert result.files == 1


def test_blob_shared_with_another_artifact_is_kept():
    old = make_attachment(days=8)
    other = ArtifactFactory.create(blob=old.blob, path="b.txt")

    cleanup_objects()

    assert not Artifact.objects.filter(pk=old.pk).exists()
    assert BlobObject.objects.filter(pk=other.blob_id, deletion_reserved__isnull=True).exists()
    assert stored(other.blob)


# --- 資料の版 ---


def test_version_numbers_are_not_reused_after_cleanup(app_user):
    used = make_resource_version(days=2)
    draft = SkillDraftFactory.create()
    SkillDraftAsset.objects.create(draft=draft, key="used", role=SkillAssetRole.REFERENCE, resource_version=used)
    resource = used.resource
    discarded = resource.add_version(io.BytesIO(b"v2"), "v2.md", actor=app_user)
    ResourceVersion.objects.filter(pk=discarded.pk).update(created=days_ago(2))

    cleanup_objects()

    assert not ResourceVersion.objects.filter(pk=discarded.pk).exists()
    resource.refresh_from_db()
    assert resource.add_version(io.BytesIO(b"v3"), "v3.md", actor=app_user).number == discarded.number + 1


def test_unreferenced_resource_versions_are_removed():
    draft = SkillDraftFactory.create()
    used = make_resource_version(days=2)
    SkillDraftAsset.objects.create(draft=draft, key="used", role=SkillAssetRole.REFERENCE, resource_version=used)
    discarded = make_resource_version(days=2)
    # 同じ資料の古い版だけが参照されていない
    older = make_resource_version(days=2, resource=used.resource)
    recent = make_resource_version(days=0.5)

    result = cleanup_objects()

    assert result.resources == 2
    assert set(ResourceVersion.objects.values_list("pk", flat=True)) == {used.pk, recent.pk}
    # 版がなくなった資料は消し、版が残る資料は残す
    assert not Resource.objects.filter(pk=discarded.resource_id).exists()
    assert Resource.objects.filter(pk=used.resource_id).exists()
    assert not BlobObject.objects.filter(pk__in=[discarded.blob_id, older.blob_id]).exists()


# --- wheel ---


def test_unreferenced_wheels_are_removed_a_day_after_last_use():
    unused = make_wheel(days=2)
    recent = make_wheel(days=0.5)
    referenced = make_wheel(days=2)
    revision = EnvironmentRevision.objects.create(
        conversation=ConversationMessageFactory.create().conversation,
        image="img@sha256:1",
        platform="linux/amd64",
        python_version="3.13",
    )
    revision.wheels.add(referenced)

    result = cleanup_objects()

    assert result.wheels == 1
    assert set(PythonWheel.objects.values_list("pk", flat=True)) == {recent.pk, referenced.pk}
    assert not BlobObject.objects.filter(pk=unused.blob_id).exists()


# --- 記録のない実体 ---


def put(key: str) -> str:
    get_storage().put_immutable(key, io.BytesIO(b"x"))
    return key


def dated_key(days: int) -> str:
    return f"{BlobObject.key_prefix()}{days_ago(days):%Y/%m/%d}/{generate_uid()}"


def test_new_key_has_the_database_and_the_date():
    key = BlobObject.new_key()
    assert key.startswith(BlobObject.key_prefix())
    assert key.removeprefix(BlobObject.key_prefix())[:10] == f"{timezone.now():%Y/%m/%d}"


def test_unrecorded_blobs_older_than_two_days_are_removed():
    orphan = put(dated_key(3))
    writing = put(dated_key(1))
    recorded = BlobObject.put(io.BytesIO(b"x"))
    # 記録したものは日付が古くても消さない
    recorded_key = put(dated_key(3))
    recorded.locations.update(key=recorded_key)
    # ほかのDBのもの・DBの識別子のない以前のkeyは触らない
    others = [put(f"blobs/0000000000000000/2020/01/01/{generate_uid()}"), put(f"blobs/2020/01/{generate_uid()}")]

    result = cleanup_objects()

    storage = get_storage()
    assert result.objects == 1
    assert not storage.exists(orphan)
    assert all(storage.exists(key) for key in [writing, recorded_key, *others])


def write_temporary(root, directory: str, name: str, *, days: float):
    path = root / directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    at = days_ago(days).timestamp()
    os.utime(path, (at, at))
    return path


def test_stale_temporary_files_of_this_database_are_removed(tmp_path):
    root = tmp_path / "objects"
    prefix = BlobObject.key_prefix()
    old = write_temporary(root, f"{prefix}2026/12/01", ".tmp-old", days=2)
    new = write_temporary(root, f"{prefix}2026/12/01", ".tmp-new", days=0.5)
    run = RunFactory.create(conversation=ConversationFactory.create())
    snapshot = write_temporary(root, f"snapshots/runs/{run.uid}", ".tmp-snap", days=2)
    # ほかのDBのもの・このDBにないRunのものは触らない
    others = [
        write_temporary(root, "blobs/0000000000000000/2026/12/01", ".tmp-other", days=2),
        write_temporary(root, f"snapshots/runs/{generate_uid()}", ".tmp-unknown", days=2),
    ]

    result = cleanup_objects()

    assert result.temporaries == 2
    assert not old.exists()
    assert not snapshot.exists()
    assert new.exists()
    assert all(path.exists() for path in others)


# --- dry-run・コマンド ---


def test_dry_run_counts_without_removing(capsys):
    attachment = make_attachment(days=8)
    version = make_resource_version(days=2)
    wheel = make_wheel(days=2)
    orphan = put(dated_key(3))

    call_command("cleanup_objects", "--dry-run")

    out = capsys.readouterr().out
    assert "送らなかった添付: 1件が対象" in out
    assert "参照のない資料の版: 1件が対象" in out
    assert "参照のないwheel: 1件が対象" in out
    assert "保存先の記録のない実体: 1件が対象" in out
    assert Artifact.objects.filter(pk=attachment.pk).exists()
    assert ResourceVersion.objects.filter(pk=version.pk).exists()
    assert PythonWheel.objects.filter(pk=wheel.pk).exists()
    assert get_storage().exists(orphan)

    call_command("cleanup_objects")

    out = capsys.readouterr().out
    assert "送らなかった添付: 1件を消しました" in out
    assert "ファイルの実体: 3件" in out
    assert not Artifact.objects.filter(pk=attachment.pk).exists()
