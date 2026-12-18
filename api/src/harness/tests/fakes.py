"""テスト用のProvider Adapter。決めた応答を順に返し、送られた要求を記録する"""

from collections.abc import Iterator, Sequence
from typing import Any

from llm.providers.base import (
    ChatEvent,
    ChatRequest,
    Completed,
    ProviderAdapter,
    ProviderError,
    ProviderState,
    StopReason,
    TextDelta,
    ToolCall,
    ToolCallRequested,
    Usage,
)


def reply(text: str, *, stop: StopReason = StopReason.END, state: dict[str, Any] | None = None) -> list[ChatEvent]:
    events: list[ChatEvent] = [TextDelta(text)] if text else []
    if state:
        events.append(ProviderState(state))
    return [*events, Usage(100, 20), Completed(stop, "req-1")]


def calls(*items: tuple[str, str, dict[str, Any]], text: str = "") -> list[ChatEvent]:
    events: list[ChatEvent] = [TextDelta(text)] if text else []
    events += [ToolCallRequested(ToolCall(call_id, name, args)) for call_id, name, args in items]
    return [*events, Usage(100, 20), Completed(StopReason.TOOL_USE, "req-2")]


class FakeAdapter(ProviderAdapter):
    def __init__(self, script: Sequence[Sequence[ChatEvent | ProviderError] | ProviderError]):
        self.script = list(script)
        self.requests: list[ChatRequest] = []

    def __call__(self, connection, **kwargs) -> "FakeAdapter":
        # Runnerの adapter_factory として使う
        return self

    def stream(self, request: ChatRequest) -> Iterator[ChatEvent]:
        self.requests.append(request)
        if not self.script:
            raise AssertionError("no more scripted responses")
        item = self.script.pop(0)
        if isinstance(item, ProviderError):
            raise item
        for event in item:
            # 途中まで届いてから失敗する応答
            if isinstance(event, ProviderError):
                raise event
            yield event

    def list_models(self) -> list[str]:
        return []


class FakeSession:
    """Dockerを使わないSandboxSession。ensure() で `error` を投げる"""

    def __init__(self, run, attempt, *, heartbeat=None, error: Exception | None = None, oom: bool = False):
        self.run = run
        self.attempt = attempt
        self.error = error
        self.oom = oom
        self.sandbox = None
        self.restored = None
        self.jobs: dict = {}

    @property
    def started(self) -> bool:
        return False

    def ensure(self):
        raise self.error or AssertionError("the sandbox is not available in this test")

    def running_jobs(self) -> list:
        return []

    def take_notice(self) -> str:
        return ""

    def out_of_memory(self) -> bool:
        return self.oom

    def suspend(self, *, snapshot=True):
        return None

    def close(self) -> None:
        pass
