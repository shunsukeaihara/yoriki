"""実行の残骸の清掃（design.md §8）。

- `cleanup_worker()`：このWorkerのホストに残ったもの。各ホストのcronから管理コマンド `cleanup_worker` で動かす
  （Q2のScheduleはクラスタのどれか1台でしか動かないため。deployment.md §7）
  - コンテナ：終わったAttempt・leaseの切れたAttemptのSandbox（Sandboxを起動するときにも消す。sandbox.py）
  - 作業領域：`YORIKI_WORKSPACES_DIR/attempts/` に残った、生きていないAttemptのディレクトリ（同じRunのほかのAttemptが
    動いていても消す。作業領域はAttemptごとのもの）
- `cleanup_objects()`：参照のないファイル。どのホストからも同じに見えるので、Q2のSchedule（run.tasks.cleanup_objects）と
  管理コマンド `cleanup_objects` で動かす
  - 送らなかった添付（7日）、どこからも参照されない資料の版と、版がなくなった資料（1日）、どの環境の版からも参照
    されないwheel（最後に使ってから1日）。行を消し、ほかから参照されていない実体に削除の予約の印を付けて、予約した
    もの（物理削除で消し残したものを含む）を保存先から消す（run/blobs.py）
  - 保存先に残った、確定する前に落ちたsnapshotとサブエージェントへのコピーの実体（Checkpointにも Subagentにも
    記録がないobject）と、DBに記録する前に落ちたファイルの実体（BlobLocationに記録がないobject。2日より前の日付の
    keyだけ）
  - Localの保存先に残った書き込み途中の一時ファイル（`.tmp-`。1日）

どれも、このDBにあるRunのものだけを扱い、他のDBのもの・どのDBのものか分からないものは触らない。
"""

import logging
import os
import shutil
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import astuple, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, QuerySet
from django.utils import timezone

from artifact.models import Artifact, ArtifactKind, BlobLocation, BlobObject
from artifact.storage import StorageBackend, StorageError, get_storage
from conversation.models import Conversation
from resources.models import Resource, ResourceVersion
from run.blobs import delete_reserved_blobs, reserve_blobs
from run.models import Checkpoint, ExecutionAttempt, Run, Subagent
from runtime.launcher import Launcher, SandboxUnavailable
from runtime.models import EnvironmentRevision, PackageBundle, PythonWheel
from skill.models import SkillAssetBinding, SkillDraftAsset, SkillEvaluationAsset, SkillEvaluationCase
from utils.fields import NANOID_ALPHABET, NANOID_SIZE

from .sandbox import attempt_dir_name, attempts_root, stale_sandboxes

logger = logging.getLogger(__name__)

# leaseが切れてからこの時間は、まだ動いているものとして扱う。leaseの確認の中で始めた書込み（Checkpointの作成等）が
# commitされる前に、その実体を消さないため
LEASE_GRACE = timedelta(hours=1)
# 実体を探す保存先のkeyの接頭辞。2つ目の階層がRunのuid（harness/sandbox.py の suspend()、harness/tools/subagent.py）
OBJECT_PREFIXES = ("snapshots/runs/", "subagents/")
# DBに記録する前に落ちたファイルの実体を消すまでの日数。書いてから記録するまで（大きいファイルの回収、packageの
# インストール）の間に消さないよう、keyの日付がこれより前のものだけを見る
BLOB_GRACE = timedelta(days=2)
# 書き込みの途中で落ちた一時ファイルを消すまでの時間
TEMPORARY_GRACE = timedelta(days=1)
# 送らなかった添付を消すまでの日数（画面は送る前の添付をメモリにしか持たないので、開いたままのタブにも足りる長さ）
UNSENT_ATTACHMENT_DAYS = 7
# どこからも参照されない資料の版（作ってから）・wheel（最後に使ってから）を消すまでの時間
UNUSED_GRACE = timedelta(days=1)
BATCH = 500


@dataclass(frozen=True)
class WorkerCleanupResult:
    """消した数（dry-runでは対象の数）。`failed` は消そうとして消せなかった数"""

    sandboxes: int
    workspaces: int
    failed: int


@dataclass(frozen=True)
class ObjectCleanupResult:
    """消した数（dry-runでは対象の数）。`objects` は記録のない保存先の実体、`temporaries` は一時ファイル、
    `attachments`・`resources`・`wheels` は消した行、`files`・`size` は削除を予約して保存先から消したファイルの実体
    （dry-runでは予約済みのものだけ）。`failed` は消そうとして消せなかった数"""

    objects: int
    failed: int
    temporaries: int = 0
    attachments: int = 0
    resources: int = 0
    wheels: int = 0
    files: int = 0
    size: int = 0


def cleanup_worker(
    *, dry_run: bool = False, launcher_factory: Callable[[], Launcher] | None = None
) -> WorkerCleanupResult:
    sandboxes, failed_sandboxes = _cleanup_sandboxes(launcher_factory or Launcher, dry_run)
    workspaces, failed_workspaces = _cleanup_workspaces(dry_run)
    result = WorkerCleanupResult(
        sandboxes=sandboxes, workspaces=workspaces, failed=failed_sandboxes + failed_workspaces
    )
    if not dry_run and (result.sandboxes or result.workspaces or result.failed):
        logger.info(
            "worker cleanup: %d sandboxes, %d workspaces, %d failed", result.sandboxes, result.workspaces, result.failed
        )
    return result


def cleanup_objects(
    *, dry_run: bool = False, storage_factory: Callable[[], StorageBackend] | None = None
) -> ObjectCleanupResult:
    attachments = _cleanup_unsent_attachments(dry_run)
    resources = _cleanup_resource_versions(dry_run)
    wheels = _cleanup_wheels(dry_run)
    if dry_run:
        reserved = BlobObject.objects.filter(deletion_reserved__isnull=False)
        files, size, failed_files = reserved.count(), sum(reserved.values_list("size", flat=True)), 0
    else:
        files, size, failed_files = delete_reserved_blobs()
    storage = (storage_factory or get_storage)()
    objects, failed_objects = _cleanup_objects(lambda: storage, dry_run)
    temporaries, failed_temporaries = _cleanup_temporaries(storage, dry_run)
    result = ObjectCleanupResult(
        objects=objects,
        failed=failed_files + failed_objects + failed_temporaries,
        temporaries=temporaries,
        attachments=attachments,
        resources=resources,
        wheels=wheels,
        files=files,
        size=size,
    )
    if not dry_run and any(astuple(result)):
        logger.info(
            "object cleanup: %d objects, %d temporaries, %d attachments, %d resource versions, %d wheels, "
            "%d files (%d bytes), %d failed",
            result.objects,
            result.temporaries,
            result.attachments,
            result.resources,
            result.wheels,
            result.files,
            result.size,
            result.failed,
        )
    return result


def _known_runs(uids: Iterable[str], *, settled: bool = False) -> set[str]:
    """このDBにあるRunのuid。`settled` なら、生きているAttempt（親・サブエージェント）がないものだけ"""
    rows = Run.objects.all()
    if settled:
        live = ExecutionAttempt.objects.filter(
            run=OuterRef("pk"), ended__isnull=True, lease_expires__gt=timezone.now() - LEASE_GRACE
        )
        rows = rows.exclude(Exists(live))
    found: set[str] = set()
    uids = sorted(uids)
    for start in range(0, len(uids), BATCH):
        found.update(rows.filter(uid__in=uids[start : start + BATCH]).values_list("uid", flat=True))
    return found


def _is_uid(value: str) -> bool:
    return len(value) == NANOID_SIZE and all(c in NANOID_ALPHABET for c in value)


# --- コンテナ ---


def _cleanup_sandboxes(launcher_factory: Callable[[], Launcher], dry_run: bool) -> tuple[int, int]:
    try:
        launcher = launcher_factory()
    except SandboxUnavailable as exc:
        # Dockerのないサーバーで動いた（Sandboxを起動しないので、残ったコンテナもない）
        logger.info("skipping the sandbox cleanup: %s", exc)
        return 0, 0
    stale = stale_sandboxes(launcher)
    if dry_run:
        return len(stale), 0
    for container_id, attempt_id in stale:
        logger.info("removing a stale sandbox of attempt %s", attempt_id)
        launcher.remove(container_id)
    # 消せなかったものは Sandbox.remove() がログに残す。次の清掃で数え直す
    left = {container_id for container_id, _ in stale_sandboxes(launcher)}
    failed = sum(1 for container_id, _ in stale if container_id in left)
    return len(stale) - failed, failed


# --- 作業領域 ---


def _parse_dir_name(name: str) -> tuple[str, str | None, int] | None:
    """`attempt_dir_name()` の逆。Runのuid、サブエージェントのuid、試行番号"""
    parts = name.split("-")
    if len(parts) not in (2, 3) or not parts[-1].isdigit() or not all(_is_uid(p) for p in parts[:-1]):
        return None
    return parts[0], parts[1] if len(parts) == 3 else None, int(parts[-1])


def _cleanup_workspaces(dry_run: bool) -> tuple[int, int]:
    root = attempts_root()
    if root.is_symlink() or not root.is_dir():
        return 0, 0
    found: dict[str, Path] = {}
    with os.scandir(root) as entries:
        for entry in entries:
            # 専用rootの直下のディレクトリだけ。symlinkは辿らない（design.md §8）
            if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                continue
            if _parse_dir_name(entry.name) is not None:
                found[entry.name] = Path(entry.path)
    if not found:
        return 0, 0
    known = _known_runs({name.split("-")[0] for name in found})
    alive = {
        attempt_dir_name(run_uid, subagent_uid, number)
        for run_uid, subagent_uid, number in ExecutionAttempt.objects.filter(
            run__uid__in=known, ended__isnull=True, lease_expires__gt=timezone.now() - LEASE_GRACE
        ).values_list("run__uid", "subagent__uid", "number")
    }
    targets = [path for name, path in found.items() if name not in alive and name.split("-")[0] in known]
    if dry_run:
        return len(targets), 0
    removed = failed = 0
    for path in targets:
        try:
            shutil.rmtree(path, onexc=_ignore_missing)
        except OSError:
            logger.warning("cannot remove the workspace %s", path.name, exc_info=True)
            failed += 1
        else:
            removed += 1
    return removed, failed


def _ignore_missing(function, path, exc: BaseException) -> None:
    # Workerが同時に消している（Attemptの終わりの close()）
    if not isinstance(exc, FileNotFoundError):
        raise exc


# --- 保存先 ---


def _cleanup_objects(storage_factory: Callable[[], StorageBackend], dry_run: bool) -> tuple[int, int]:
    """新しく保存する先（既定の保存先）だけを見る。記録のない実体は保存するときにしかできず、保存するのは既定の保存先"""
    storage = storage_factory()
    try:
        targets = _orphaned_snapshots(storage) + _orphaned_blobs(storage)
    except StorageError:
        logger.warning("cannot list the objects of %s; skipping the object cleanup", storage.backend_id, exc_info=True)
        return 0, 0
    if dry_run:
        return len(targets), 0
    removed = failed = 0
    for key in targets:
        try:
            storage.delete(key)
        except StorageError:
            logger.warning("cannot delete the orphaned object %s", key, exc_info=True)
            failed += 1
        else:
            logger.info("removed an orphaned object %s", key)
            removed += 1
    return removed, failed


def _orphaned_snapshots(storage: StorageBackend) -> list[str]:
    """確定する前に落ちたsnapshotとサブエージェントへのコピー（CheckpointにもSubagentにも記録がないもの）"""
    by_run: dict[str, list[str]] = defaultdict(list)
    for prefix in OBJECT_PREFIXES:
        for key in storage.list_keys(prefix):
            parts = key.split("/")
            run_uid = parts[prefix.count("/")] if len(parts) > prefix.count("/") + 1 else ""
            if _is_uid(run_uid):
                by_run[run_uid].append(key)
    # 生きているAttemptがないことを確かめてから記録を読む（逆だと、その間に確定したCheckpointの実体を消しうる）
    settled = _known_runs(by_run, settled=True)
    keys = [key for run_uid in sorted(settled) for key in by_run[run_uid]]
    targets: list[str] = []
    for start in range(0, len(keys), BATCH):
        batch = keys[start : start + BATCH]
        referenced = set(
            Checkpoint.objects.filter(storage=storage.backend_id, key__in=batch).values_list("key", flat=True)
        ) | set(
            Subagent.objects.filter(copy_storage=storage.backend_id, copy_key__in=batch).values_list(
                "copy_key", flat=True
            )
        )
        targets.extend(key for key in batch if key not in referenced)
    return targets


def _orphaned_blobs(storage: StorageBackend) -> list[str]:
    """DBに記録する前に落ちたファイルの実体（このDBの `blobs/<DBの識別子>/<年>/<月>/<日>/` の下で、BLOB_GRACEより
    前の日付のkeyのうち、BlobLocationに記録がないもの）。書いてから記録するまでの間のものは、日付で除く"""
    prefix = BlobObject.key_prefix()
    cutoff = (timezone.now() - BLOB_GRACE).date()
    keys = [key for key in storage.list_keys(prefix) if (day := _key_date(key, prefix)) is not None and day < cutoff]
    targets: list[str] = []
    for start in range(0, len(keys), BATCH):
        batch = keys[start : start + BATCH]
        referenced = set(
            BlobLocation.objects.filter(backend=storage.backend_id, key__in=batch).values_list("key", flat=True)
        )
        targets.extend(key for key in batch if key not in referenced)
    return targets


def _key_date(key: str, prefix: str) -> date | None:
    """`BlobObject.new_key()` の形（`<年>/<月>/<日>/<ID>`）なら、その日付"""
    parts = key.removeprefix(prefix).split("/")
    if len(parts) != 4 or not _is_uid(parts[3]) or not all(p.isdigit() for p in parts[:3]):
        return None
    try:
        return date(int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        return None


def _cleanup_temporaries(storage: StorageBackend, dry_run: bool) -> tuple[int, int]:
    """書き込みの途中で落ちた一時ファイル（TEMPORARY_GRACEより前のもの）。このDBのもの（`blobs/<DBの識別子>/` の下と、
    このDBにあるRunのsnapshot・サブエージェントへのコピーの下）だけを見る"""
    cutoff = timezone.now() - TEMPORARY_GRACE
    try:
        targets = [path for path, at in storage.list_temporaries(BlobObject.key_prefix()) if at < cutoff]
        by_run: dict[str, list[str]] = defaultdict(list)
        for prefix in OBJECT_PREFIXES:
            for path, at in storage.list_temporaries(prefix):
                parts = path.removeprefix(prefix).split("/")
                if at < cutoff and len(parts) > 1 and _is_uid(parts[0]):
                    by_run[parts[0]].append(path)
    except StorageError:
        logger.warning("cannot list the temporary files of %s", storage.backend_id, exc_info=True)
        return 0, 0
    known = _known_runs(by_run)
    targets += [path for uid in sorted(known) for path in by_run[uid]]
    if dry_run:
        return len(targets), 0
    removed = failed = 0
    for path in targets:
        try:
            storage.delete_temporary(path)
        except StorageError:
            logger.warning("cannot delete the temporary file %s", path, exc_info=True)
            failed += 1
        else:
            removed += 1
    return removed, failed


# --- 参照のない記録 ---


def _cleanup_unsent_attachments(dry_run: bool) -> int:
    """アップロードしたが、メッセージで送らなかった添付（UNSENT_ATTACHMENT_DAYS日）"""
    cutoff = timezone.now() - timedelta(days=UNSENT_ATTACHMENT_DAYS)
    candidates = list(_unsent_attachments(cutoff).values_list("pk", "conversation_id"))
    if dry_run:
        return len(candidates)
    removed = 0
    for pk, conversation_id in candidates:
        with transaction.atomic():
            # 送るとき（Artifact.attach()）と同じく会話の行をロックしてから確かめ直す
            Conversation.objects.select_for_update().filter(pk=conversation_id).first()
            artifact = _unsent_attachments(cutoff).select_for_update(of=("self",)).filter(pk=pk).first()
            if artifact is None:
                continue
            blob_id = artifact.blob_id
            artifact.delete()
            reserve_blobs([blob_id])
            removed += 1
    return removed


def _unsent_attachments(cutoff: datetime) -> QuerySet[Artifact]:
    return Artifact.objects.filter(
        kind=ArtifactKind.ATTACHMENT, path="", run__isnull=True, created__lt=cutoff, messages__isnull=True
    )


def _cleanup_resource_versions(dry_run: bool) -> int:
    """どこからも参照されない資料の版（公開せずに捨てたDraftの資料等。UNUSED_GRACE）と、版がなくなった資料"""
    cutoff = timezone.now() - UNUSED_GRACE
    candidates = list(_unused_resource_versions(cutoff).values_list("pk", "resource_id"))
    if dry_run:
        return len(candidates)
    removed = 0
    for pk, resource_id in candidates:
        try:
            with transaction.atomic():
                Resource.objects.select_for_update().filter(pk=resource_id).first()
                version = _unused_resource_versions(cutoff).select_for_update().filter(pk=pk).first()
                if version is None:
                    continue
                blob_id = version.blob_id
                version.delete()
                Resource.objects.filter(pk=resource_id).exclude(
                    Exists(ResourceVersion.objects.filter(resource=OuterRef("pk")))
                ).delete()
                reserve_blobs([blob_id])
        except IntegrityError:
            # 確かめた後に、まだcommitしていない参照があった（FKの確認はcommitのとき）。次の清掃でまた調べる
            logger.info("resource version %s got referenced while cleaning up", pk)
            continue
        removed += 1
    return removed


def _unused_resource_versions(cutoff: datetime) -> QuerySet[ResourceVersion]:
    return ResourceVersion.objects.filter(created__lt=cutoff).exclude(
        Exists(SkillAssetBinding.objects.filter(resource_version=OuterRef("pk")))
        | Exists(SkillDraftAsset.objects.filter(resource_version=OuterRef("pk")))
        | Exists(SkillEvaluationAsset.objects.filter(resource_version=OuterRef("pk")))
        | Exists(SkillEvaluationCase.files.through.objects.filter(resourceversion=OuterRef("pk")))
    )


def _cleanup_wheels(dry_run: bool) -> int:
    """どの環境の版からも参照されないwheel（最後に使ってからUNUSED_GRACE）"""
    cutoff = timezone.now() - UNUSED_GRACE
    candidates = list(_unused_wheels(cutoff).values_list("pk", flat=True))
    if dry_run:
        return len(candidates)
    removed = 0
    for pk in candidates:
        try:
            with transaction.atomic():
                wheel = _unused_wheels(cutoff).select_for_update().filter(pk=pk).first()
                if wheel is None:
                    continue
                blob_id = wheel.blob_id
                wheel.delete()
                reserve_blobs([blob_id])
        except IntegrityError:
            logger.info("wheel %s got referenced while cleaning up", pk)
            continue
        removed += 1
    return removed


def _unused_wheels(cutoff: datetime) -> QuerySet[PythonWheel]:
    return PythonWheel.objects.filter(last_used__lt=cutoff).exclude(
        Exists(EnvironmentRevision.wheels.through.objects.filter(pythonwheel=OuterRef("pk")))
        | Exists(PackageBundle.wheels.through.objects.filter(pythonwheel=OuterRef("pk")))
    )
