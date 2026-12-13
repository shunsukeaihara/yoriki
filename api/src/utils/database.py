"""このDBを、ほかのDBと見分けるための識別子。Sandboxのラベル（harness/sandbox.py）と、ファイルの実体のkey
（artifact/models.py の `BlobObject.new_key()`）に使い、清掃で、ほかのDBのものを触らないようにする（design.md §8）"""

import hashlib
import logging

from django.db import DatabaseError, connection, transaction

logger = logging.getLogger(__name__)


def database_label() -> str:
    """PostgreSQLのクラスタの識別子とDBの名前。

    クラスタの識別子は作ったときに決まるので、接続先のホストの設定を変えても変わらず、同じ名前のDBを持つ別の
    クラスタとも重ならない。読めない環境では名前だけにする（deployment.md §7）
    """
    name = str(connection.settings_dict["NAME"])
    if name not in _cluster_ids:
        try:
            _cluster_ids[name] = _read_cluster_id()
        except DatabaseError:
            logger.warning("cannot read the cluster identifier of the database; using its name only")
            _cluster_ids[name] = ""
    cluster = _cluster_ids[name]
    return f"{cluster}/{name}" if cluster else name


def database_key() -> str:
    """`database_label()` を保存先のkeyの1つの階層に使える形にしたもの（SHA-256の先頭16文字）"""
    return hashlib.sha256(database_label().encode()).hexdigest()[:16]


def _read_cluster_id() -> str:
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT system_identifier FROM pg_control_system()")
        row = cursor.fetchone()
    return str(row[0]) if row else ""


# DBの名前ごとのクラスタの識別子（変わらないので、プロセスの中で一度だけ読む）
_cluster_ids: dict[str, str] = {}
