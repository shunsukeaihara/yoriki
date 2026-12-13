"""参照のなくなったファイルの実体（BlobObject）を消す（design.md §8）。agentセッションの物理削除（run/purge.py）と、
参照のないファイルの清掃（harness/cleanup.py の `cleanup_objects()`）から使う。

行を消すのと同じtransactionで、ほかから参照されていない実体に削除の予約の印を付け（`reserve_blobs()`）、commitの後に
保存先から消して、消せたものだけ行を消す（`delete_reserved_blobs()`）。消せなかったものは印が残り、次に流したときに
消し直す。
"""

import logging
from collections.abc import Iterable

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from artifact.models import Artifact, BlobObject
from artifact.storage import StorageError, get_storage
from resources.models import ResourceVersion
from runtime.models import PythonWheel

logger = logging.getLogger(__name__)


def blob_in_use() -> Q:
    """ほかから参照されているBlobObject（Artifact、Skillの資料の版、wheel）。Tool結果の画像（RunEventの中の参照）は
    含まない。画像は呼出しごとに別のBlobObjectにするので、ほかと共有しない"""
    return Q(
        Exists(Artifact.objects.filter(blob=OuterRef("pk")))
        | Exists(ResourceVersion.objects.filter(blob=OuterRef("pk")))
        | Exists(PythonWheel.objects.filter(blob=OuterRef("pk")))
    )


def reserve_blobs(blob_ids: Iterable[int]) -> None:
    """ほかから参照されていないものに削除の予約の印を付ける。参照していた行を消したtransactionの中で呼ぶ"""
    BlobObject.objects.filter(pk__in=list(blob_ids)).exclude(blob_in_use()).update(deletion_reserved=timezone.now())


def delete_reserved_blobs() -> tuple[int, int, int]:
    """削除を予約したBlobObjectを保存先から消し、消せたものの行を消す。（消した数、大きさ、消せずに残った数）"""
    removed = size = failed = 0
    for blob in BlobObject.objects.filter(deletion_reserved__isnull=False).prefetch_related("locations"):
        if BlobObject.objects.filter(pk=blob.pk).filter(blob_in_use()).exists():
            # 予約の後に参照されたものは消さない（参照のないBlobObjectを新しく参照する操作はないので、ふつうは起きない）
            BlobObject.objects.filter(pk=blob.pk).update(deletion_reserved=None)
            continue
        try:
            for location in blob.locations.all():
                get_storage(location.backend).delete(location.key)
        except (StorageError, OSError):
            logger.warning("cannot delete the object of blob %s", blob.uid, exc_info=True)
            failed += 1
            continue
        blob.delete()
        removed += 1
        size += blob.size
    return removed, size, failed
