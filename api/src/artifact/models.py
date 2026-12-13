"""成果物とファイル（Artifact Service。design.md §5.1、§7.8）。

Artifactは利用者に見せるファイルの単位（会話の添付、エージェントの成果物）で、中身は不変のBlobObjectを参照する。
BlobObjectの置き場所はBlobLocation（保存先のIDとkey）に記録し、保存先を変えても同じArtifactのIDで扱う。
保存は、先にbytesを書いて大きさとhashを確かめてから、DBの参照を確定する（ファイルとDBを1つのtransactionとはみなさない。
DBに記録する前に失敗したbytesは、参照のないobjectとして清掃で消す）。
"""

import mimetypes
import posixpath
import re
import unicodedata
from typing import IO, Self, cast

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from utils.database import database_key
from utils.fields import NanoidField, generate_uid

from .storage import StoredObject, get_storage

# ファイル名に使わない文字（パスの区切り、制御文字、Windowsで使えない文字）
UNSAFE_NAME_CHARS = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')
MAX_NAME_LENGTH = 200
# 多くのファイルシステムの名前の上限（255バイト）から、同じ名前のときに付ける「 (2)」等の分を残したUTF-8のバイト数
MAX_NAME_BYTES = 230
# Connectorの結果を置く /workspace/input の中のディレクトリ（harness.md §10.2）
CONNECTOR_RESULTS_DIR = "connectors"
# サブエージェントが返したファイルを置く /workspace/input の中のディレクトリ（harness.md §10.11）
SUBAGENT_RESULTS_DIR = "subagents"


def clean_filename(name: str) -> str:
    """利用者・エージェントが付けたファイル名を、表示とSandboxの中の名前に使える形にする。パスは含めない"""
    name = unicodedata.normalize("NFC", name.replace("\\", "/").rsplit("/", 1)[-1])
    name = UNSAFE_NAME_CHARS.sub("_", name).strip().lstrip(".").strip()
    if len(name) > MAX_NAME_LENGTH:
        stem, ext = posixpath.splitext(name)
        name = stem[: MAX_NAME_LENGTH - len(ext)] + ext if len(ext) <= 20 else name[:MAX_NAME_LENGTH]
    if len(name.encode()) > MAX_NAME_BYTES:
        # 日本語の名前は1文字が3バイトなので、文字数の上限の中でもSandboxに置けないことがある
        stem, ext = posixpath.splitext(name)
        ext_bytes = len(ext.encode())
        if ext_bytes <= 20:
            name = _cut_bytes(stem, MAX_NAME_BYTES - ext_bytes) + ext
        else:
            name = _cut_bytes(name, MAX_NAME_BYTES)
    return name.strip() or "file"


def _cut_bytes(text: str, limit: int) -> str:
    """UTF-8で `limit` バイト以内になるよう、文字の途中で切らずに切る"""
    return text.encode()[:limit].decode("utf-8", "ignore")


def input_paths(names: list[str], used: set[str]) -> list[str]:
    """添付を置く /workspace/input の中の名前。`used` は会話で既に使った名前。同じ名前があれば「名前 (2).拡張子」の
    ようにする（前の添付を置き換えない）。Connectorの結果を置くディレクトリと同じ名前にしない"""
    used = {*used, CONNECTOR_RESULTS_DIR, SUBAGENT_RESULTS_DIR}
    paths = []
    for name in names:
        stem, ext = posixpath.splitext(name)
        path, number = name, 1
        while path in used:
            number += 1
            path = f"{stem} ({number}){ext}"
        used.add(path)
        paths.append(path)
    return paths


def guess_content_type(name: str) -> str:
    """ファイル名から決める。ブラウザが送るContent-Typeは使わない（`text/html` と名乗らせない）"""
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


class BlobObject(models.Model):
    """不変のbytes。作成後に変更しない"""

    uid = NanoidField(unique=True)
    sha256 = models.CharField(_("SHA-256"), max_length=64, db_index=True)
    size = models.PositiveBigIntegerField(_("大きさ"))
    # agentセッションの物理削除で、参照がなくなったので消すと予約した日時。保存先から消せたら行を消し、消せなければ
    # 残って次の物理削除で消し直す（design.md §8）
    deletion_reserved = models.DateTimeField(_("削除の予約日時"), null=True, blank=True, db_index=True)

    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("ファイルの中身")
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.uid

    @staticmethod
    def key_prefix() -> str:
        """このDBのファイルの実体を置くkeyの接頭辞（`blobs/<DBの識別子>/`）。ほかのDBと保存先を共有していても、
        清掃で自分のものだけを見るため（design.md §8）"""
        return f"blobs/{database_key()}/"

    @classmethod
    def new_key(cls, prefix: str | None = None) -> str:
        """保存先のkey（`blobs/<DBの識別子>/<年>/<月>/<日>/<ID>`）。サーバーが作り、ファイル名は使わない
        （design.md §7.8）。日付は、記録する前に落ちた実体を清掃するときに、書いている途中のものを除くのに使う。
        DBに触らないスレッドで作るときは、先に `key_prefix()` を読んで `prefix` に渡す"""
        now = timezone.now()
        return f"{prefix or cls.key_prefix()}{now:%Y/%m/%d}/{generate_uid()}"

    @classmethod
    def register(cls, stored: StoredObject, backend_id: str) -> "BlobObject":
        """保存し終えたbytesを記録する。呼び出し側のtransactionの中で呼ぶ"""
        blob = cls.objects.create(sha256=stored.sha256, size=stored.size)
        BlobLocation.objects.create(blob=blob, backend=backend_id, key=stored.key)
        return blob

    @classmethod
    def write(cls, src: IO[bytes], *, prefix: str | None = None) -> tuple[StoredObject, str]:
        """既定の保存先に書くだけで、記録しない。（書いたもの、保存先）。後で register() で記録する（DBの行ロックを
        持つ前に書いておくため。記録しなかったものは、参照のないobjectとして清掃で消す）"""
        storage = get_storage()
        return storage.put_immutable(cls.new_key(prefix), src), storage.backend_id

    @classmethod
    def put(cls, src: IO[bytes]) -> "BlobObject":
        """既定の保存先に書いてから記録する"""
        return cls.register(*cls.write(src))

    def location(self) -> "BlobLocation":
        return self.locations.order_by("-pk")[0]

    def open(self) -> IO[bytes]:
        location = self.location()
        return get_storage(location.backend).open_read(location.key)


class BlobLocation(models.Model):
    """BlobObjectを置いた場所。保存先を移すときは、新しい場所を足してから読む先を切り替える（design.md §7.10）"""

    blob = models.ForeignKey(BlobObject, on_delete=models.CASCADE, related_name="locations")
    backend = models.CharField(_("保存先"), max_length=100)
    key = models.CharField(_("保存先のkey"), max_length=300)

    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("ファイルの場所")
        verbose_name_plural = verbose_name
        constraints = [models.UniqueConstraint(fields=["backend", "key"], name="uniq_blob_location")]

    def __str__(self):
        return f"{self.backend}:{self.key}"


class ArtifactKind(models.IntegerChoices):
    ATTACHMENT = 1, _("添付")
    OUTPUT = 2, _("成果物")
    # エージェントがConnectorで読んだ結果（datasource_query のCSV。design.md §4.9.1）。/workspace/input に置く
    CONNECTOR_RESULT = 3, _("Connectorの結果")
    # サブエージェントが返したファイル（harness.md §10.11）。親の /workspace/input/subagents/ に置く。
    # 画面の成果物には出さない
    SUBAGENT_RESULT = 4, _("サブエージェントの結果")


class ArtifactQuerySet(models.QuerySet):
    def owned_by(self, user) -> Self:
        return self.filter(owner=user, deleted=False)

    def sent_inputs(self, conversation_id: int) -> Self:
        """会話で送り、Runが取り込んだ添付（/workspace/input に置くもの）。まだ取り込んでいない依頼（受付済みの
        追加指示・次の依頼）と取り消した依頼のメッセージの添付は、その依頼が始まるまで見せない。確認への回答に添えた
        添付は、指定したSkill・Connectorを取り込む前でも回答として渡している（design.md §5.5）"""
        from conversation.models import InstructionState  # noqa: PLC0415  conversationがartifactを参照するため

        pending = (InstructionState.RECEIVED, InstructionState.DISCARDED)
        sent = self.filter(conversation_id=conversation_id, kind=ArtifactKind.ATTACHMENT, deleted=False).exclude(
            path=""
        )
        waiting = sent.filter(messages__instruction__state__in=pending, messages__instruction__is_answer=False)
        return sent.exclude(pk__in=waiting.values("pk"))

    def latest_output(self, conversation_id: int, path: str, *, run=None) -> "Artifact | None":
        """会話の成果物のうち、`/workspace/output` のそのパスの最新のもの（変わっていないファイルは回収し直さないので、
        同じ会話の前のRunのものもある）。`run` を渡すと、そのRunの成果物だけから探す（Workspaceを引き継がないタスクの
        Runで、修正チャットの前の実行のものを使わない）"""
        outputs = self.select_related("blob").filter(
            conversation_id=conversation_id, kind=ArtifactKind.OUTPUT, path=path, deleted=False
        )
        if run is not None:
            outputs = outputs.filter(run=run)
        latest = outputs.order_by("-created", "-pk").first()
        return cast("Artifact | None", latest)

    def subagent_results(self, conversation_id: int) -> Self:
        """会話のRunのサブエージェントが返したファイル（/workspace/input/subagents/ に置くもの）"""
        return self.filter(conversation_id=conversation_id, kind=ArtifactKind.SUBAGENT_RESULT, deleted=False)

    def connector_results(self, conversation_id: int) -> Self:
        """会話のRunがConnectorで読んだ結果（/workspace/input/connectors/ に置くもの）。同じ会話の次の依頼でも読める
        （authorization.md §6.1）"""
        return self.filter(conversation_id=conversation_id, kind=ArtifactKind.CONNECTOR_RESULT, deleted=False)


class Artifact(models.Model):
    """利用者に見せるファイル。中身（blob）は変えず、変わったファイルは新しいArtifactにする"""

    uid = NanoidField(unique=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="artifacts", verbose_name=_("所有者")
    )
    conversation = models.ForeignKey(
        "conversation.Conversation",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="artifacts",
        verbose_name=_("会話"),
    )
    # 成果物・Connectorの結果を作ったRun。会話の添付では空で、タスクのRunが受け取ったファイル（Webhookのpayload）では
    # そのRun
    run = models.ForeignKey(
        "run.Run", on_delete=models.CASCADE, null=True, blank=True, related_name="artifacts", verbose_name=_("実行")
    )
    # サブエージェントがConnectorで読んだ結果なら、その子。親の /workspace/input には置かない（harness.md §10.11）
    subagent = models.ForeignKey(
        "run.Subagent",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        verbose_name=_("サブエージェント"),
    )
    blob = models.ForeignKey(BlobObject, on_delete=models.PROTECT, related_name="+", verbose_name=_("中身"))
    kind = models.PositiveSmallIntegerField(_("種別"), choices=ArtifactKind.choices)
    name = models.CharField(_("ファイル名"), max_length=255)
    # Sandboxの中の場所。添付は /workspace/input の中の名前（メッセージで送ったときに決める）、
    # 成果物は /workspace/output からの相対パス、Connectorの結果は /workspace/input からの相対パス
    path = models.CharField(_("パス"), max_length=1000, blank=True)
    content_type = models.CharField(_("形式"), max_length=200)

    created = models.DateTimeField(auto_now_add=True, db_index=True)
    deleted = models.BooleanField(default=False)

    objects = ArtifactQuerySet.as_manager()

    class Meta:
        verbose_name = _("成果物・添付")
        verbose_name_plural = verbose_name
        indexes = [models.Index(fields=["conversation", "kind", "-created"])]

    def __str__(self):
        return self.name

    @property
    def size(self) -> int:
        return self.blob.size

    @property
    def sha256(self) -> str:
        return self.blob.sha256

    @classmethod
    def upload(cls, src: IO[bytes], name: str, *, owner, conversation) -> "Artifact":
        """会話に添付するファイルを保存する。Sandboxの中の名前は、メッセージで送ったときに決める（attach()）"""
        name = clean_filename(name)
        blob = BlobObject.put(src)
        return cls.objects.create(
            owner=owner,
            conversation=conversation,
            blob=blob,
            kind=ArtifactKind.ATTACHMENT,
            name=name,
            content_type=guess_content_type(name),
        )

    @classmethod
    def attach(cls, conversation, artifacts: list["Artifact"], *, run=None, fresh: bool = False) -> None:
        """メッセージで送る添付に、/workspace/input の中の名前を決める（input_paths()）。会話の行ロックの中で呼ぶ。

        名前の重なりは会話の添付の中で見る。Workspaceを引き継がないタスクのRun（修正チャット）では、そのRunの添付の
        中だけで見る（`run`。最初の依頼の添付は、まだRunがないので `fresh`）。動かし直しても同じ名前で置くため"""
        if fresh:
            used: set[str] = set()
        else:
            existing = cls.objects.filter(conversation=conversation, kind=ArtifactKind.ATTACHMENT).exclude(path="")
            if run is not None:
                existing = existing.filter(run=run)
            used = set(existing.values_list("path", flat=True))
        for artifact, path in zip(artifacts, input_paths([a.name for a in artifacts], used), strict=True):
            artifact.path = path
            artifact.save(update_fields=["path"])

    @classmethod
    def create_output(cls, run, path: str, blob: BlobObject) -> "Artifact":
        """Sandboxの /workspace/output から回収したファイルを、Runの成果物として記録する"""
        name = clean_filename(posixpath.basename(path))
        return cls.objects.create(
            owner=run.owner,
            conversation_id=run.conversation_id,
            run=run,
            blob=blob,
            kind=ArtifactKind.OUTPUT,
            name=name,
            path=path,
            content_type=guess_content_type(name),
        )

    @classmethod
    def create_subagent_result(cls, run, path: str, blob: BlobObject) -> "Artifact":
        """サブエージェントが返したファイルを記録する。`path` は /workspace/input からの相対パス
        （subagents/<子のID>/ の下）"""
        name = clean_filename(posixpath.basename(path))
        return cls.objects.create(
            owner=run.owner,
            conversation_id=run.conversation_id,
            run=run,
            blob=blob,
            kind=ArtifactKind.SUBAGENT_RESULT,
            name=name,
            path=path,
            content_type=guess_content_type(name),
        )

    @classmethod
    def create_connector_result(cls, run, path: str, name: str, blob: BlobObject, subagent=None) -> "Artifact":
        """Connectorで読んだ結果を記録する。`path` は /workspace/input からの相対パス（connectors/ の下）で、
        サーバーが決めた値"""
        name = clean_filename(name)
        return cls.objects.create(
            owner=run.owner,
            conversation_id=run.conversation_id,
            run=run,
            blob=blob,
            kind=ArtifactKind.CONNECTOR_RESULT,
            subagent=subagent,
            name=name,
            path=path,
            content_type=guess_content_type(name),
        )

    def describe(self) -> dict[str, object]:
        """RunEventに残す添付の一覧の1件（モデルへの説明と画面の表示に使う）"""
        return {
            "id": self.uid,
            "name": self.name,
            "path": f"/workspace/input/{self.path}",
            "size": self.size,
            "content_type": self.content_type,
        }
