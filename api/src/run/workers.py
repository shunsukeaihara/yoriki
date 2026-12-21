"""qclusterの名前と、動いていることの記録（deployment.md §6）"""

import logging
import socket
import threading

from django.db import close_old_connections, connection

logger = logging.getLogger(__name__)

_started = threading.Event()


def worker_name() -> str:
    """このqclusterの名前。コンテナのhostnameで、同じコンテナの再起動では変わらない"""
    return socket.gethostname()


def start_heartbeat(**_kwargs) -> None:
    """Q2のworkerプロセスが起動したとき（`post_spawn`）に、動いていることを記録するスレッドを始める。
    1つのqclusterのworkerプロセスがそれぞれ始めるが、`Worker.beat()` が間隔より短い記録を飛ばす"""
    if _started.is_set():
        return
    _started.set()
    threading.Thread(target=_beat_forever, name="yoriki-worker-heartbeat", daemon=True).start()


def _beat_forever() -> None:
    from .models import WORKER_HEARTBEAT_SECONDS, Worker  # noqa: PLC0415  appsの準備の後に読む

    name = worker_name()
    stop = threading.Event()
    while True:
        try:
            close_old_connections()
            Worker.beat(name)
        except Exception:
            logger.exception("worker %s: failed to record heartbeat", name)
        finally:
            # 間隔の間は接続を持たない（workerプロセスの接続数を増やさない）
            connection.close()
        stop.wait(WORKER_HEARTBEAT_SECONDS)
