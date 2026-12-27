"""エージェントの実行のループ（harness.md §4）。

1ステップは「区切りの確認 → 文脈の組立 → モデルの呼出し → 要求されたToolの実行 → 結果の記録」だけで、業務の
振る舞いはToolとSkillで与える。書込みはすべて `Run.fenced()` の中で行い、実行の権利を失ったAttemptは何も書かない。
"""

import contextlib
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal
from functools import partial
from typing import Any

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.translation import gettext as _

from artifact.models import Artifact, BlobObject
from conversation.dispatch import user_message_data
from conversation.evaluation import deliver as deliver_evaluation
from conversation.models import (
    ConversationMessage,
    InstructionKind,
    InstructionState,
    MessageRole,
    UserInstruction,
)
from delivery.channels.outbound import queue_question
from llm import limits
from llm.providers import get_adapter
from llm.providers.base import (
    ChatEvent,
    ChatRequest,
    Completed,
    Message,
    ProviderAdapter,
    ProviderError,
    ProviderState,
    StopReason,
    TextDelta,
    TextPart,
    ToolCall,
    ToolCallRequested,
    ToolChoice,
    Usage,
    UsageProgress,
)
from llm.providers.cancel import StreamCanceller
from run.dispatch import enqueue_run
from run.errors import LeaseLost
from run.models import (
    MAX_ATTEMPTS,
    SCRIPT_CALL_PREFIX,
    Checkpoint,
    ClarificationKind,
    ClarificationRequest,
    ClarificationStatus,
    ExecutionAttempt,
    Run,
    RunEndReason,
    RunEvent,
    RunEventKind,
    RunKind,
    RunPrompt,
    RunStatus,
    RunTrigger,
    Subagent,
    ToolInvocation,
    ToolStatus,
    Worker,
)
from run.tasks import CLARIFICATION_TTL
from runtime.launcher import SandboxUnavailable
from skill.models import SkillEvaluation
from stream.notifier import notify_delta
from usage import budget as budgets
from usage.models import BudgetReservation, UsageLedger, UsagePurpose, estimate_cost

from . import compaction, subagents, tasks
from .catalogs import rebuild_catalogs, refreshes_catalogs
from .context import (
    ADDITIONAL_INSTRUCTION_PREFIX,
    CHOSEN_WITH_ANSWER,
    RUNTIME_CONTEXT_TAG,
    TRIM,
    Item,
    build_items,
    inherited_items,
    parts_to_json,
    pending_tool_calls,
    provider_key,
)
from .context import runtime_context as build_runtime_context
from .intake import UNUSABLE_NOTE, Chosen, take_chosen
from .prompts import system_prompt
from .recovery import request_model_switch
from .result_files import missing_files
from .sandbox import OUT_OF_MEMORY_FAILURE, OUT_OF_MEMORY_NOTICE, WORKSPACE_ROLLED_BACK, Job, SandboxSession, Suspended
from .script_connectors import ScriptConnectors
from .skill_edit import revoked_edit
from .skills import explicit_versions
from .task_edit import revoked_task_edit
from .tools import ALL_TOOLS, CONNECTOR_TOOLS, SANDBOX_TOOLS, WORKSPACE_WRITING_TOOLS, output
from .tools.base import Effect, Tool, ToolContext, ToolResult
from .tools.prepare_notification import PREPARE_NOTIFICATION
from .tools.request_skill_edit import REQUEST_SKILL_EDIT
from .tools.request_task_edit import REQUEST_TASK_EDIT
from .tools.skill_admin import CREATE_SKILL, SKILL_ADMIN_TOOLS
from .tools.skill_tool import SKILL
from .tools.subagent import SUBAGENT_TOOLS
from .tools.submit_result import NAME as SUBMIT_RESULT
from .tools.submit_result import make_submit_result_tool, original_schema
from .tools.task_admin import TASK_ADMIN_TOOLS
from .tools.test_skill_draft import TEST_SKILL_DRAFT

logger = logging.getLogger(__name__)

MAX_STEPS = 200
# プロバイダの障害の再試行の間隔（秒）。1秒から倍にして最大30秒（harness.md §10.8）
RETRY_DELAYS = (1, 2, 4, 8, 16)
# LLM出力の差分をまとめて送る間隔（秒。realtime.md §4.1）
DELTA_INTERVAL = 0.15
# モデルの呼出しの間にleaseを延ばす間隔（秒）
HEARTBEAT_INTERVAL = 20
# モデルの呼出しと再試行の待ちの間に、停止を確かめる間隔（秒）
STOP_INTERVAL = 1
# 1つのRunの実行時間の上限（秒）。作業中の間の合計で、ステップの区切りで判定する（harness.md §4.4）
MAX_RUN_SECONDS = 60 * 60
# 1つのAttemptの上限（秒）。Q2のtimeout（Q_CLUSTER_TIMEOUT）で切られる前に、保存して移る（harness.md §4.4）
ATTEMPT_LIMIT_SECONDS = 55 * 60
# 親が動き終えて待つ間に、ジョブ・発言・回答・停止を確かめる間隔（秒）
WATCH_INTERVAL = 1
# 同じ呼出し・同じエラーを繰り返したときに、注意を添える回数と、止める回数（harness.md §11.3）
REPEAT_WARN, REPEAT_STOP = 3, 5
# prepare_notification の繰り返し。Runを失敗にせず、このRunではもう出さない
NOTIFICATION_CLOSED = "notification_closed"
NOTIFICATION_GIVE_UP = (
    "prepare_notification failed repeatedly and is no longer available: the notification is sent with the last "
    "prepared one, or in the standard form. Write your final reply."
)
NOTIFICATION_DONE = (
    "The notification is prepared; prepare_notification is no longer available because you called it repeatedly. "
    "Write your final reply."
)
# 応答の異常（空、出力の上限で切れた）を許す回数
MAX_NUDGES = 3
# 並べて実行するToolの数の上限（harness.md §7.6）
MAX_PARALLEL = 4
# Tool呼出し（ask_user・request_skill_edit・request_task_edit・test_skill_draft）に対応する確認。結果はその呼出しへの
# 結果として記録する
TOOL_CLARIFICATIONS = (
    ClarificationKind.QUESTION,
    ClarificationKind.SKILL_EDIT,
    ClarificationKind.TASK_EDIT,
    ClarificationKind.EVALUATION,
)

REPEAT_NOTICE = (
    "\n\n[You are repeating the same tool call with identical arguments. Check the previous result and try a "
    "different approach or different arguments.]"
)
SAME_ERROR_NOTICE = (
    "\n\n[Repeating the same call will not fix this error. Correct the arguments or change the approach.]"
)
RUNNING_JOBS_NOTICE = (
    "Background jobs or subagents are still running: {jobs}. This work must not finish while they run, and "
    "submit_result is rejected until they end. Decide whether you still need them: stop them with job_kill or "
    "subagent_kill if not. If you reply without stopping them, the work waits for them and you are called again when "
    "one finishes."
)
RESULT_REQUIRED_NOTICE = (
    "This work must end with submit_result. Check the result, call submit_result with it, and then write your final "
    "reply."
)
RESULT_RESET_NOTICE = (
    "The result you submitted was cleared because the user gave a new instruction. Apply it, then call "
    "submit_result again with the updated result."
)
RESULT_GRACE_NOTICE = (
    "The maximum number of steps is near: this is the last step in which you can call tools. Call submit_result "
    "now with the result you have, and note anything unfinished in it if the schema allows."
)
STEP_LIMIT_NOTICE = (
    "The maximum number of steps for this request has been reached. Tools are now disabled. Reply with text only: "
    "summarize what you have done, what remains, and what the user should do next."
)
TIME_GRACE_NOTICE = (
    "The time limit for this work has been reached: this is the last step in which you can call tools. Call "
    "submit_result now with the result you have, and note anything unfinished in it if the schema allows."
)
TIME_LIMIT_NOTICE = (
    "The time limit for this request has been reached. Tools are now disabled. Reply with text only: summarize what "
    "you have done, what remains, and what the user should do next."
)

BUDGET_LIMIT_NOTICE = (
    "The budget for this work is almost used up. Tools are now disabled. Reply with text only: summarize what you "
    "have done, what remains, and what the user should do next."
)
BUDGET_LOW_NOTICE = (
    "Less than 20% of this month's budget for this work remains. Focus on what matters most and avoid unnecessary "
    "steps."
)
COST_LIMIT_NOTICE = (
    "The cost limit for this request has been reached. Tools are now disabled. Reply with text only: summarize what "
    "you have done, what remains, and what the user should do next."
)
COST_LOW_NOTICE = (
    "Less than 20% of the cost limit for this request remains. Focus on what matters most and avoid unnecessary steps."
)

# 予算で止める終わり方（月間予算と、Runごとの金額の上限。design.md §9.1・§9.4）
BUDGET_END_REASONS = (RunEndReason.BUDGET, RunEndReason.COST_LIMIT)


def budget_end_reason(exc: budgets.BudgetExhausted) -> RunEndReason:
    return RunEndReason.COST_LIMIT if isinstance(exc, budgets.RunCostExhausted) else RunEndReason.BUDGET


def budget_error(run: Run, end_reason: RunEndReason = RunEndReason.BUDGET) -> str:
    if end_reason == RunEndReason.COST_LIMIT:
        return budgets.run_cost_error(run)
    return _("「%(name)s」の今月の予算を使い切ったので、作業を止めました。") % {"name": run.budget}


class ContextOverflow(Exception):
    pass


class RepeatedErrors(Exception):
    """同じ呼出し・同じエラーを繰り返した。Runを失敗にする"""


@dataclass
class ModelResponse:
    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    provider_state: dict[str, Any] | None = None
    usage: Usage | None = None
    completed: Completed | None = None
    # 途中で分かった利用量。打ち切ったときだけ使う
    progress: Usage | None = None
    # 何か届いた（プロバイダが要求を処理し始めた）
    received: bool = False

    def add(self, event: ChatEvent) -> str:
        """届いたものを足す。文の差分なら、その文を返す"""
        self.received = True
        match event:
            case TextDelta(text=text):
                self.text += text
                return text
            case ToolCallRequested(call=call):
                self.calls.append(call)
            case ProviderState(data=data):
                self.provider_state = data
            case UsageProgress(usage=usage):
                self.progress = usage
            case Usage():
                self.usage = event
            case Completed():
                self.completed = event
        return ""

    def stopped_usage(self, input_tokens: int) -> Usage:
        """打ち切った応答の利用量。届いた利用量がなければ、入力は要求の見積もり（`input_tokens`）、出力は届いた文の
        長さ（1文字を1 tokenとして数える）で見積もる"""
        if self.usage is not None:
            return self.usage
        usage = self.progress or Usage(input_tokens, 0)
        return replace(usage, output_tokens=max(usage.output_tokens, len(self.text)))


class WaitInterrupted(Exception):
    """モデルの枠・再試行・応答を待つのをやめて、区切りへ戻る（停止の依頼等。枠の待ちでは、Attemptの上限・Workerの
    drain等でも。harness.md §10.8）"""


class Runner:
    def __init__(
        self,
        attempt: ExecutionAttempt,
        *,
        adapter_factory: Callable[..., ProviderAdapter] = get_adapter,
        sleep: Callable[[float], None] = time.sleep,
        session_factory: Callable[..., SandboxSession] = SandboxSession,
    ):
        self.attempt = attempt
        self.run_obj: Run = Run.objects.select_related(
            "conversation", "owner", "model_version__connection", "model_version__profile", "runtime_version"
        ).get(pk=attempt.run_id)
        self.adapter_factory = adapter_factory
        self.sleep = sleep
        # サブエージェントのAttemptなら、その子（SubagentRunner）。記録はすべて子のものにする（harness.md §10.11）
        self.subagent: Subagent | None = attempt.subagent
        extra = {"subagent": self.subagent} if self.subagent is not None else {}
        self.session = session_factory(self.run_obj, attempt, heartbeat=attempt.heartbeat, **extra)
        # 今実行しているToolの呼出しのID（Runnerのスレッドのもの）。スクリプトからの呼出しの記録に添える
        self.current_call_id = ""
        self.owner_thread = threading.get_ident()
        # Skillのスクリプトからの要求（design.md §4.9.6）。このRunに今出しているToolで、呼べるかを決める
        self.session.script_handler = ScriptConnectors(
            self.run_obj,
            attempt,
            session=self.session,
            exposed=lambda: frozenset(t.name for t in self.tools),
            current_call=lambda: self.current_call_id,
        )
        # このAttemptを始めたときのRunEventの最後のsequence。読んだファイルの版の記録を選ぶのに使う
        self.start_sequence = 0
        self.warned_running_jobs = False
        # 最後に _checkpoint() で保存したときの結果。Runを終えるときに、止めたジョブを記録に書く
        self.last_saved: Suspended | None = None
        # 親が動き終え、ジョブが残っているのでWorkerを手放さずに待つ（_watch()）
        self.holding = False
        self.tools: tuple[Tool, ...] = ()
        # Skillで決まるTool（Run開始時に固定したManifestから作る。Runの中では変わらない）
        self.skill_tools: tuple[Tool, ...] | None = None
        # prepare_notification を繰り返したので、このRunでは出さない（_with_repeat_notice()）。Noneなら記録から読む
        self.notification_closed: bool | None = None
        self.nudges = 0
        # 最後に保存したときの /workspace/output のファイルと中身（SHA-256）。_checkpoint() が更新する
        self.workspace_outputs: dict[str, str] = {}
        self.compacted_for_overflow = False
        # 要約が空・元より大きかったので、このAttemptでは古いTool結果の置き換えまでにする（harness.md §9.4）
        self.summary_disabled = False
        self.repeats: dict[str, int] = {}
        self.last_call_key = ""
        self.last_error_key = ""
        self.error_repeats = 0
        # 同じ会話の前の依頼から引き継ぐ文脈（親のRunは終わっていて変わらないので、最初に1回だけ読む）
        self.inherited: list[Item] = []

    # --- 入口 ---

    def run(self) -> None:
        try:
            self._resume()
            while self._step() or self._watch():
                pass
        except LeaseLost:
            logger.info("run %s: attempt %s lost the lease", self.run_obj.uid, self.attempt.number)
        except RepeatedErrors:
            self._fail(RunEndReason.REPEATED_ERRORS, _("同じ操作を繰り返していて、作業が進みませんでした。"))
        except SandboxUnavailable as exc:
            logger.warning("run %s: sandbox unavailable: %s", self.run_obj.uid, exc)
            with contextlib.suppress(LeaseLost):
                self._sandbox_failure(exc)
        except Exception:
            logger.exception("run %s: unexpected error", self.run_obj.uid)
            with contextlib.suppress(LeaseLost):
                self._fail(RunEndReason.INTERNAL, _("内部のエラーで実行を続けられませんでした。"))
        finally:
            self.session.close()
            self.attempt.end()

    # --- 記録 ---

    def _record(self, kind: RunEventKind, data: dict[str, Any], comment: str = "") -> RunEvent:
        with self.run_obj.fenced(self.attempt) as run:
            return RunEvent.record(run, kind, data, comment=comment, subagent=self.subagent)

    def _events(self) -> list[RunEvent]:
        """このRunner（親か子）の記録だけ。子の文脈は親のものと混ぜない（harness.md §5.6・§10.11）"""
        return list(RunEvent.objects.filter(run=self.run_obj, subagent=self.subagent).order_by("sequence"))

    def _refresh(self) -> Run:
        run = Run.objects.select_related("owner", "model_version__connection", "model_version__profile").get(
            pk=self.run_obj.pk
        )
        # 依頼した人も読み直す（無効にされた・所属を外されたら、Skill・Connectorを次の区切りから使わせない。
        # 所属の判定はユーザーのオブジェクトに保存されるので、前のものを使い回さない）
        self.run_obj.owner = run.owner
        self.run_obj.status = run.status
        # 実行中に会話を機密にしたら、次の区切りから機密のRunとして扱う（モデルの切り替え・Connectorの判定）
        self.run_obj.handles_sensitive_data = run.handles_sensitive_data
        self.run_obj.model_version = run.model_version
        self.run_obj.effort = run.effort
        self.run_obj.step_count = run.step_count
        self.run_obj.active_seconds = run.active_seconds
        self.run_obj.running_since = run.running_since
        self.run_obj.manifest = run.manifest
        return self.run_obj

    # --- 再開 ---

    def _resume(self) -> None:
        """結果のないTool呼出しを閉じ、Workspaceの食い違いと実行時の文脈の変化を追記する（harness.md §11.1）"""
        events = self._events()
        self.start_sequence = events[-1].sequence if events else 0
        self.inherited = inherited_items(self.run_obj)
        self.tools = self._exposed_tools()
        tools = {t.name: t for t in self.tools}
        # 前のAttemptで、Skillのスクリプトからの呼出しの途中で止まったもの（leaseを失った側は記録を閉じられない）。
        # スクリプトはもうないので、結果不明として閉じる
        with self.run_obj.fenced(self.attempt) as run:
            ToolInvocation.objects.filter(
                run=run,
                subagent=self.subagent,
                call_id__startswith=SCRIPT_CALL_PREFIX,
                status__in=(ToolStatus.REQUESTED, ToolStatus.RUNNING),
            ).exclude(attempt=self.attempt).update(status=ToolStatus.UNKNOWN, ended=timezone.now())
        # 実行中のRunに回答待ちの確認が残っていれば、前のAttemptが待ちに移る前に止まったもの。答えられないので閉じる
        ClarificationRequest.objects.filter(
            run=self.run_obj, kind__in=TOOL_CLARIFICATIONS, status=ClarificationStatus.OPEN
        ).update(status=ClarificationStatus.CANCELLED)
        # 続けられなくなったRun（タスクの停止・Skillの失効等）では、読むだけのToolもやり直さない（次の区切りで止める。
        # authorization.md §6）
        revoked = self._revoked() is not None
        for call in pending_tool_calls(events):
            tool = tools.get(call["name"])
            if tool is not None and tool.replay_safe and not revoked:
                # 読むだけのToolは、同じ引数で実行し直す
                self._run_tool(tool, ToolCall(call["id"], call["name"], call["arguments"]))
                continue
            text = (
                "The previous attempt was interrupted while this tool call was running, and its result was not "
                "recorded. Its outcome is unknown. If the operation only reads data or is safe to repeat, call it "
                "again. If it may have changed files or external systems, check the current state first. "
                "Do not retry blindly."
            )
            self._record_tool_result(call["id"], call["name"], ToolResult.error(text), ToolStatus.UNKNOWN)
        self._out_of_memory_notice()
        self._workspace_notices(self._events())
        context = self._runtime_context()
        last = next(
            (
                e
                for e in reversed(events)
                if e.kind == RunEventKind.CONTEXT and e.data.get("text", "").startswith(RUNTIME_CONTEXT_TAG)
            ),
            None,
        )
        if last is None or last.data.get("text") != context:
            self._record(RunEventKind.CONTEXT, {"text": context})

    def _runtime_context(self) -> str:
        user = self.run_obj.owner
        return build_runtime_context(self.run_obj, user_name=user.display_name or user.email)

    def _out_of_memory_notice(self) -> None:
        """前のAttemptのSandboxがメモリの上限を超えて止まったなら、モデルに知らせる（同じことを繰り返させない）"""
        previous = (
            self.run_obj.attempts.filter(subagent__isnull=True, number__lt=self.attempt.number)
            .order_by("-number")
            .first()
        )
        version = self.run_obj.runtime_version
        if previous is None or version is None or not previous.failure.startswith(OUT_OF_MEMORY_FAILURE):
            return
        text = OUT_OF_MEMORY_NOTICE.format(memory_mb=version.memory_mb)
        self._record(RunEventKind.CONTEXT, {"text": text, "sandbox": "out_of_memory"})

    def _workspace_notices(self, events: list[RunEvent]) -> None:
        """新しいAttemptのWorkspaceは最後のCheckpointから戻る。それより後にファイルを変えたTool呼出しと、
        保存の前に止めたジョブを、モデルに知らせる（harness.md §8.3・§11.1）"""
        if self.run_obj.runtime_version_id is None:
            return
        checkpoint = Checkpoint.latest_for(self.run_obj)
        own = checkpoint if checkpoint is not None and checkpoint.run_id == self.run_obj.pk else None
        notices = [e for e in events if e.kind == RunEventKind.CONTEXT and e.data.get("workspace")]
        since = max([own.sequence if own else 0, *(e.sequence for e in notices if e.data["workspace"] == "reset")])
        lost = self._lost_work(events, since)
        if lost:
            # Sandboxは最初のSandboxのToolで起動して戻すので、ここでは戻せたかがまだ分からない。
            # 戻せなかったときは、その時点で知らせる（SandboxSession.notice）
            if own is not None:
                state = "go back to the last saved state of this work"
            elif checkpoint is not None:
                state = "go back to their state at the start of this request"
            else:
                state = "are empty again"
            parts = [
                f"The previous attempt was interrupted. The files in /workspace/work and /workspace/output {state}. "
                "Background jobs from that attempt are not running anymore, and their results are unknown.",
                *lost,
            ]
            text = "[" + " ".join(parts) + "]"
            self._record(RunEventKind.CONTEXT, {"text": text, "workspace": "reset"})
        if own is not None and own.stopped_jobs and not any(e.data.get("checkpoint") == own.uid for e in notices):
            jobs = ", ".join(f"{j['job_id']} (`{j['command']}`)" for j in own.stopped_jobs)
            text = (
                f"[These background jobs were stopped when the work paused, and they are not running now: {jobs}. "
                "Run them again if you still need them.]"
            )
            self._record(RunEventKind.CONTEXT, {"text": text, "workspace": "jobs_stopped", "checkpoint": own.uid})
        if own is not None and not any(e.data.get("finished_jobs") == own.uid for e in events):
            self._report_jobs_finished_while_paused(own)

    def _report_jobs_finished_while_paused(self, checkpoint: Checkpoint) -> None:
        """確認待ちの間に終わったジョブを、回答で動き出すときに知らせる。確認の呼出しと結果の間に記録を挟まないよう、
        Workerを手放すときにはCheckpointに残し、ここで記録する（harness.md §8.3）"""
        # 途中で落ちて残りの通知が失われないよう、まとめて記録する
        with self.run_obj.fenced(self.attempt) as run:
            _record_saved_jobs(run, checkpoint.finished_jobs, checkpoint.uid)

    def _record_jobs_at_end(self, run: Run) -> None:
        """Runを終えるtransactionで呼ぶ。止めたジョブと親が結果を見ていないジョブを記録に書き、次のRunの文脈に入れる
        （harness.md §5.6）。Checkpointからの知らせは同じRunの中でしか読まない"""
        saved = self.last_saved
        if saved is None:
            return
        if saved.stopped:
            jobs = ", ".join(f"{j['job_id']} (`{j['command']}`)" for j in saved.stopped)
            text = f"[These background jobs were stopped when this work ended: {jobs}. Run them again if needed.]"
            RunEvent.record(run, RunEventKind.CONTEXT, {"text": text})
        _record_saved_jobs(run, saved.finished, "")

    @staticmethod
    def _lost_work(events: list[RunEvent], since: int) -> list[str]:
        """Workspaceを戻したときに失われた、`since` より後の変更をモデルに伝える文"""
        changed = [
            f"{e.data['name']} ({e.data['call_id']})"
            for e in events
            if e.kind == RunEventKind.TOOL_RESULT
            and e.sequence > since
            and e.data.get("name") in WORKSPACE_WRITING_TOOLS
        ]
        # 退避した出力のファイルも、戻した時点より後のものは消えている
        spilled = [
            path
            for e in events
            if e.kind == RunEventKind.TOOL_RESULT and e.sequence > since
            for path in (e.data.get("meta") or {}).get("spilled", [])
        ]
        parts = []
        if changed:
            parts.append(
                "These later tool calls changed files, and their effects are not in the current files: "
                f"{', '.join(changed[:20])}. Check the current files and redo what is needed. Read a file again "
                "before you edit it."
            )
        if spilled:
            parts.append(
                f"The saved full outputs of earlier tool calls are gone: {', '.join(spilled[:20])}. Call the tool "
                "again if you need the full output."
            )
        return parts

    def _sandbox_notice(self, notice: str) -> str:
        """Sandboxを起動したときの知らせ。1つ前の世代へ戻したなら、戻した時点より後の変更も伝える"""
        if notice != WORKSPACE_ROLLED_BACK:
            return notice
        restored = self.session.restored
        if restored is None:
            return notice
        # 戻した世代が前のRunのものなら、その後のRunの変更も失われている
        events = (
            RunEvent.objects.filter(
                run__conversation_id=self.run_obj.conversation_id,
                run_id__gte=restored.run_id,
                subagent__isnull=True,
                kind=RunEventKind.TOOL_RESULT,
            )
            .exclude(run_id=restored.run_id, sequence__lte=restored.sequence)
            .order_by("run_id", "sequence")
        )
        return " ".join([notice, *(f"[{part}]" for part in self._lost_work(list(events), 0))])

    # --- ステップ ---

    def _step(self) -> bool:
        """1ステップを進める。続けるならTrue"""
        try:
            return self._advance()
        except WaitInterrupted:
            # 待つのをやめた理由は、次の区切りで扱う。圧縮の途中だったかもしれないので、やり直せるようにする
            self.compacted_for_overflow = False
            return True

    def _advance(self) -> bool:
        if not self._boundary():
            return False
        run = self.run_obj
        version = run.model_version
        self.tools = self._exposed_tools()
        final = self._final_limit()
        if final == RunEndReason.STEP_LIMIT:
            self._record(RunEventKind.CONTEXT, {"text": STEP_LIMIT_NOTICE})
        elif final == RunEndReason.TIME_LIMIT:
            self._record(RunEventKind.CONTEXT, {"text": TIME_LIMIT_NOTICE})
        elif run.step_count == MAX_STEPS - 1 and self._result_missing():
            # 上限の前に1回だけ、今ある結果で業務結果を確定する猶予を与える（harness.md §4.4）
            self._record(RunEventKind.CONTEXT, {"text": RESULT_GRACE_NOTICE})
        system = self._system_prompt()
        prompt = RunPrompt.store(system, [self._tool_json(t) for t in self.tools])
        events = self._events()
        self._record_header(prompt, events)
        items = build_items(run, events, self.inherited)

        if compaction.estimate_tokens(events, items) > compaction.threshold(version):
            reduced = self._reduce(system, items)
            if reduced is not None:
                return reduced

        outcome = self._ask_within_budget(system, items, events, final=final)
        if isinstance(outcome, bool):
            return outcome
        result, limit = outcome
        if limit is not None:
            return self._finish_at_step_limit(result.text, limit)
        if not result.calls:
            return self._handle_reply(result)
        return self._execute_calls(result.calls)

    def _final_limit(self) -> RunEndReason | None:
        """ステップ数・実行時間の上限に達していれば、Toolを使わない最後のまとめのステップにする（harness.md §4.4）。
        実行時間は、業務結果を確定していないRunに1回だけ猶予のステップを置いてから。猶予は、その後にモデルが応答して
        初めて使ったことにする（同じ区切りで圧縮だけをしたときは、圧縮の後に知らせ直す）"""
        if self.run_obj.step_count >= MAX_STEPS:
            return RunEndReason.STEP_LIMIT
        if not self._time_over():
            return None
        if not self._result_missing():
            return RunEndReason.TIME_LIMIT
        mine = RunEvent.objects.filter(run=self.run_obj, subagent=self.subagent)
        grace = mine.filter(kind=RunEventKind.CONTEXT, data__time_grace=True).order_by("-sequence").first()
        if grace is not None:
            later = mine.filter(sequence__gt=grace.sequence)
            if later.filter(kind=RunEventKind.ASSISTANT_MESSAGE).exists():
                return RunEndReason.TIME_LIMIT
            if not later.filter(kind=RunEventKind.COMPACTION).exists():
                return None
        self._record(RunEventKind.CONTEXT, {"text": TIME_GRACE_NOTICE, "time_grace": True})
        return None

    def _time_over(self) -> bool:
        return self.run_obj.active_time() >= timedelta(seconds=MAX_RUN_SECONDS)

    def _system_prompt(self) -> str:
        return system_prompt(self.tools)

    def _ask_within_budget(
        self, system: str, items, events, *, final: RunEndReason | None
    ) -> tuple[ModelResponse, RunEndReason | None] | bool:
        """予算を予約してモデルを呼び、応答と利用量を記録して予約を精算する。応答と、最後のまとめのステップなら上限の
        種類（ステップ数・予算）を返す。応答が得られなければ、ステップを続けるかどうか"""
        version = self.run_obj.model_version
        input_tokens = compaction.estimate_tokens(events, items) + len(system)
        reserved = self._reserve_step(estimate_cost(version, input_tokens), final)
        if reserved is None:
            return False
        reservation, limit = reserved
        if limit is not None and final is None:
            # 予算の上限の知らせを今記録したので、最後の呼出しに入れる
            items = build_items(self.run_obj, self._events(), self.inherited)
        try:
            result = self._ask_model(system, items, input_tokens=input_tokens, final=limit is not None)
            if isinstance(result, bool):
                return result
            self._record_response(result, UsagePurpose.STEP, images_sent=compaction.images_sent(items))
        finally:
            budgets.settle(reservation)
        self._notify_budget_low()
        return result, limit

    def _reserve_step(
        self, estimate: Decimal, final: RunEndReason | None
    ) -> tuple[BudgetReservation | None, RunEndReason | None] | None:
        """ステップの予算を予約する（harness.md §10.6）。予約と、最後のまとめのステップなら上限の種類を返す。

        通常のステップは、まとめの1回分を残して予約する。予約できなくなったら、まとめの分が残っていれば、Toolを使わない
        最後の1ステップにする。それもできなければ失敗にしてNone。月間予算もRunごとの上限も無制限なら予約しない。
        終わり方は、月間予算なら `budget`、Runごとの金額の上限なら `cost_limit`"""
        run = self.run_obj
        try:
            reservation = budgets.reserve(run, self.attempt, estimate, margin=Decimal(0) if final else estimate)
        except budgets.BudgetExhausted as exc:
            reason = budget_end_reason(exc)
        else:
            return reservation, final
        if final is None:
            try:
                reservation = budgets.reserve(run, self.attempt, estimate)
            except budgets.BudgetExhausted as exc:
                reason = budget_end_reason(exc)
            else:
                notice = COST_LIMIT_NOTICE if reason == RunEndReason.COST_LIMIT else BUDGET_LIMIT_NOTICE
                self._record(RunEventKind.CONTEXT, {"text": notice})
                return reservation, reason
        self._fail(reason, budget_error(run, reason))
        return None

    def _notify_budget_low(self) -> None:
        """月間予算・Runごとの上限の残りが2割を切ったら、それぞれ1回だけ知らせる（harness.md §10.6）。
        親は子の文脈を読まないので、親と各サブエージェントの文脈ごとに数える"""
        run = self.run_obj
        noticed = RunEvent.objects.filter(run=run, subagent=self.subagent, kind=RunEventKind.CONTEXT)
        if not noticed.filter(data__budget_low=True).exists() and budgets.is_low(run.budget):
            self._record(RunEventKind.CONTEXT, {"text": BUDGET_LOW_NOTICE, "budget_low": True})
        if not noticed.filter(data__cost_low=True).exists() and budgets.run_is_low(run):
            self._record(RunEventKind.CONTEXT, {"text": COST_LOW_NOTICE, "cost_low": True})

    def _finish_at_step_limit(self, text: str, end_reason: RunEndReason = RunEndReason.STEP_LIMIT) -> bool:
        """ステップ数・実行時間・予算の上限の最後のまとめの応答で終える。業務結果を確定していて、ジョブの結果もすべて親が見ていれば完了に
        する（その間に追加の指示が届いていれば、取り込んで続ける）。ジョブが残っているか、結果を見ていないジョブがあれば、
        もう親を起こせないので上限の失敗にする（design.md §5.3）"""
        jobs_left = (
            self._running_jobs()
            or (self.session.started and self.session.finished_unreported())
            or self._live_subagents()
            or subagents.unreported(self.run_obj)
        )
        if any(t.name == SUBMIT_RESULT for t in self.tools) and not self._result_missing() and not jobs_left:
            return self._finish_with_reply(text, RunStatus.COMPLETED, RunEndReason.COMPLETED)
        error = budget_error(self.run_obj, end_reason) if end_reason in BUDGET_END_REASONS else ""
        self._finish_with_reply(text, RunStatus.FAILED, end_reason, error=error)
        return False

    def _ask_model(self, system: str, items, *, input_tokens: int, final: bool) -> ModelResponse | bool:
        """モデルを呼ぶ。応答が得られなければ、ステップを続けるかどうか（圧縮した・待ちや失敗にした）を返す"""
        run = self.run_obj
        version = run.model_version
        request = ChatRequest(
            model=version.model_name,
            messages=[Message("system", system), *(i.message for i in items)],
            tools=[t.definition() for t in self.tools],
            max_output_tokens=version.max_output_tokens,
            effort=run.effort or None,
            tool_choice=ToolChoice.NONE if final else ToolChoice.AUTO,
            use_cache=version.supports_prompt_caching,
            reasoning=version.supports_reasoning,
        )
        try:
            response = self._call_model(request, run.step_count + 1, input_tokens)
        except ContextOverflow:
            # まず古いTool結果を置き換える。それでも収まらなければ、1回だけ要約する
            if self._trim(items):
                return True
            if self.compacted_for_overflow or self.summary_disabled:
                self._fail(RunEndReason.CONTEXT, _("会話が長すぎて、モデルの文脈に収まりません。"))
                return False
            self.compacted_for_overflow = True
            return self._compact(system, items)
        return False if response is None else response

    def _boundary(self) -> bool:
        """安全な区切り：leaseを延ばし、停止の依頼を確かめ、追加指示を取り込む（harness.md §4.2）"""
        self.attempt.heartbeat()
        run = self._refresh()
        if run.status == RunStatus.CANCELLING:
            self._finish_cancelled()
            return False
        if run.status != RunStatus.RUNNING:
            raise LeaseLost(f"run={run.uid} status={run.status}")
        if revoked := self._revoked():
            self._fail(*revoked)
            return False
        self._apply_instructions()
        self._record_finished_jobs()
        self._record_finished_subagents()
        if self._attempt_over() or self._draining():
            self._move_to_new_attempt()
            return False
        return True

    def _attempt_over(self) -> bool:
        return timezone.now() - self.attempt.started >= timedelta(seconds=ATTEMPT_LIMIT_SECONDS)

    def _draining(self) -> bool:
        """Workerのdrain中（全体か、このWorkerだけ）で、ジョブが動いていない。ジョブが動いている間は、終わるまで（長くてもAttemptの上限まで）
        続ける（deployment.md §6）"""
        return Worker.is_draining(self.attempt.worker) and not self._running_jobs()

    def _move_to_new_attempt(self) -> None:
        """Attemptの上限に達したか、Workerのdrain中。ジョブを止めて保存し、新しいAttemptへ移る。止めたことは新しいAttemptで知らせる。
        答える人がいないRunでも、続きから動けるように保存する（harness.md §4.4、design.md §7.9）"""
        self._checkpoint(snapshot=True)
        with self.run_obj.fenced(self.attempt) as run:
            if run.status != RunStatus.CANCELLING:
                self.attempt.end()
                run.set_status(RunStatus.RETRY_WAIT, comment=_("実行の区切りで、新しい実行に切り替えます。"))
                run.set_status(RunStatus.QUEUED)
                enqueue_run(run)
                return
        self._finish_cancelled()

    def _revoked(self) -> tuple[RunEndReason, str] | None:
        """続けられなくなった理由。タスクの停止・削除・部門の無効化（authorization.md §6・§9）と、Skillの停止・権限の
        失効（design.md §3.2）は、始めた後のRunでも次の区切りから効く。編集の対象が機密になったら、読んだ中身を次の
        モデルの呼出しで送らない（harness.md §10.9）。タスクの編集のRunは、依頼した人がタスクを管理できなくなった・
        タスクが削除された・機密でない修正チャットでタスクが機密になったら止める（harness.md §10.10）"""
        run = self.run_obj
        if reason := tasks.revoked_task(run) or revoked_task_edit(run):
            return RunEndReason.TASK, reason
        if reason := revoked_edit(run):
            return RunEndReason.SKILL, reason
        return None

    def _record_finished_jobs(self) -> None:
        """終わったバックグラウンドのジョブを job.finished として記録し、モデルに知らせる（harness.md §8.3）"""
        if not self.session.started:
            return
        # バックグラウンドのジョブのスクリプトからの要求で、待っているものを処理する
        self.session.serve_script_requests()
        for job in self.session.finished_unreported():
            job.reported = True
            outcome = _job_outcome(job.stopped, job.exit_code, job.timeout_seconds)
            text = f"[Background job {job.job_id} ({job.description}) {outcome}. Read its output with job_output.]"
            self._record(
                RunEventKind.JOB_FINISHED,
                {"job_id": job.job_id, "exit_code": job.exit_code, "stopped": job.stopped, "text": text},
                comment=_job_comment(job.description, job.stopped, job.exit_code),
            )

    def _record_finished_subagents(self) -> None:
        """終わったサブエージェントを subagent.finished として記録し、親に知らせる（harness.md §10.11）。
        返したファイルを先に /workspace/input/subagents/ へ置く"""
        if not subagents.unreported(self.run_obj):
            return
        if self.session.started:
            self.session.sync_inputs()
        with self.run_obj.fenced(self.attempt) as run:
            for subagent in subagents.unreported(run):
                subagents.record_finished(run, subagent)

    def _apply_instructions(self) -> bool:
        """届いている発言を、受付順に取り込む。指定したSkill・Connectorは今の権限で確かめ直す（資料はSandboxの外から
        置くので、transactionの外で先に置く。harness.md §10.1）。取り込んだらTrue"""
        pending = list(
            UserInstruction.objects.filter(
                run=self.run_obj, kind=InstructionKind.CURRENT, state=InstructionState.RECEIVED
            )
            .select_related("message")
            .order_by("pk")
        )
        if not pending:
            return False
        # 1件ずつ置いて確かめて記録する（同じSkillを別の版で指定した発言が並んでも、前の発言の指定を失わないように）
        applied = [self._apply_one_instruction(instruction) for instruction in pending]
        if self.session.started and any(i.message.skills for i in pending):
            self._settle_chosen_assets()
        if any(applied) and self.session.started:
            # 追加指示に付いた添付を、動いているSandboxの /workspace/input にも置く
            self.session.sync_inputs()
        return any(applied)

    def _apply_one_instruction(self, pending: UserInstruction) -> bool:
        self._place_chosen_assets(take_chosen(self.run_obj, pending.message))
        with self.run_obj.fenced(self.attempt) as run:
            instruction = (
                UserInstruction.objects.select_for_update(of=("self",))
                .filter(pk=pending.pk, state=InstructionState.RECEIVED)
                .select_related("message")
                .first()
            )
            if instruction is None:
                return False
            # 資料を置く間に権限が変わりうるので、記録の直前にもう一度確かめる
            chosen = self._recheck_chosen(run, instruction.message)
            self._refresh_catalogs(run, connectors=chosen.connectors, skills=[s.entry for s in chosen.skills])
            self._apply_instruction(run, instruction, chosen)
            # 回答の本文はToolの結果で渡したが、Skill・Connectorの指定を取り込んだなら作業の条件が変わっている
            changed = not instruction.is_answer or chosen.skills or chosen.connectors
            if run.result is not None and changed:
                # 確定した業務結果は、取り込んだ指示を反映していない。確定し直させる（harness.md §10.4・§10.5）。
                # 通知の候補も前の業務結果から作ったものなので消す
                Run.objects.filter(pk=run.pk).update(result=None, notification=None, updated=timezone.now())
                self.run_obj.result = None
                self.run_obj.notification = None
                RunEvent.record(run, RunEventKind.CONTEXT, {"text": RESULT_RESET_NOTICE, "result_reset": True})
            self.run_obj.manifest = run.manifest
        return True

    def _place_chosen_assets(self, chosen: Chosen) -> None:
        """動いているSandboxへ、指定したSkillの資料を置く（transactionの外で）。置けなかったものは、記録の直前に確かめる"""
        if not self.session.started:
            return
        for item in chosen.skills:
            try:
                self.session.place_skill_assets(item.skill, item.version)
            except SandboxUnavailable as exc:
                logger.warning("run %s: cannot place skill assets: %s", self.run_obj.uid, exc)

    def _settle_chosen_assets(self) -> None:
        """先に置いた資料をManifestに合わせる（取り込まなかったSkillの資料を除き、前の版へ戻す）"""
        try:
            self.session.sync_skill_assets()
        except SandboxUnavailable as exc:
            logger.warning("run %s: cannot settle skill assets: %s", self.run_obj.uid, exc)

    def _recheck_chosen(self, run: Run, message: ConversationMessage) -> Chosen:
        """記録の直前に今の権限で確かめる。動いているSandboxに資料を置けていないSkill（置けなかった、確かめる間に公開し
        直された）は読み込まない（harness.md §10.1）"""
        chosen = take_chosen(run, message)
        if self.session.started:
            for item in list(chosen.skills):
                if not self.session.has_skill_assets(item.skill, item.version):
                    chosen.drop_skill(item, _("資料を置けませんでした"))
        return chosen

    def _apply_instruction(self, run: Run, instruction: UserInstruction, chosen: Chosen) -> None:
        """発言を `message.user` として記録する。指定したSkillはManifestへ追記する（同じtransaction）"""
        message = instruction.message
        entries = [item.entry for item in chosen.skills]
        for entry in entries:
            run.append_manifest("skill", entry)
            RunEvent.record(run, RunEventKind.SKILL_LOADED, entry, comment=entry["name"])
        for entry in chosen.connectors:
            run.append_manifest("connector", entry)
        if entries or chosen.connectors:
            run.save(update_fields=["manifest", "updated"])
        text = CHOSEN_WITH_ANSWER if instruction.is_answer else f"{ADDITIONAL_INSTRUCTION_PREFIX}\n{message.body}"
        data = user_message_data(
            message,
            text,
            skills=entries,
            connectors=chosen.connectors,
            connector_catalog=run.current_catalog("connector_catalog"),
            with_attachments=not instruction.is_answer,  # 本文と添付は回答として渡した
            result_tool=False,
        )
        if chosen.unusable:
            data["notes_text"] = UNUSABLE_NOTE
        RunEvent.record(run, RunEventKind.USER_MESSAGE, data)
        if chosen.unusable:
            ConversationMessage.objects.create(
                conversation_id=run.conversation_id,
                run=run,
                role=MessageRole.SYSTEM,
                body=_("指定したものの一部を使えませんでした（%(items)s）。") % {"items": "、".join(chosen.unusable)},
            )
        instruction.state = InstructionState.APPLIED
        instruction.applied = timezone.now()
        instruction.save(update_fields=["state", "applied", "updated"])

    def _refresh_catalogs(self, run: Run, **chosen: list[dict[str, Any]]) -> None:
        """発言を取り込むときに、Skill・Connectorの一覧を依頼した人の今の権限で作り直す。変わったらManifestに残し、
        今の一覧を `context.snapshot` で知らせる（harness.md §10.1・§10.2）。発言より先に記録する"""
        if not refreshes_catalogs(run):
            return
        skills, connectors = rebuild_catalogs(run, **chosen)
        changed = False
        for kind, value in (("skill_catalog", skills), ("connector_catalog", connectors)):
            if (run.current_catalog(kind) or None) != value:
                run.append_manifest(kind, {"value": value})
                changed = True
        if not changed:
            return
        run.save(update_fields=["manifest", "updated"])
        self.run_obj.manifest = run.manifest
        RunEvent.record(run, RunEventKind.CONTEXT, {"text": self._runtime_context()})

    def _exposed_tools(self) -> tuple[Tool, ...]:
        """Runに出すToolの一覧（harness.md §7.5）。Tool呼出しに対応しないモデルには出さない。

        会話・タスクのRunでは、指定や定義にかかわらず、使えるToolの全体と、Skillを読み込む `skill` を出す
        """
        if not self.run_obj.model_version.supports_tools:
            return ()
        tools = self._skill_tools()
        if self.run_obj.runtime_version_id is None:
            tools = tuple(t for t in tools if t not in SANDBOX_TOOLS)
        if not self.run_obj.is_interactive:
            tools = tuple(
                t for t in tools if t.name not in ("ask_user", REQUEST_SKILL_EDIT.name, REQUEST_TASK_EDIT.name)
            )
        elif self.run_obj.has_channel:
            # 対話の出口のあるタスクのRunでは、チャネルの参加者に尋ねるのは業務の質問だけ（design.md §4.7）
            tools = tuple(t for t in tools if t.name not in (REQUEST_SKILL_EDIT.name, REQUEST_TASK_EDIT.name))
        if PREPARE_NOTIFICATION in tools and self._notification_closed():
            tools = tuple(t for t in tools if t is not PREPARE_NOTIFICATION)
        if self.run_obj.runtime_version_id is not None:
            # サブエージェントは親のワークスペースのコピーの上で動くので、Sandboxを使えるRunにだけ出す
            # （harness.md §7.4）
            tools += SUBAGENT_TOOLS
        return tools

    def _notification_closed(self) -> bool:
        if self.notification_closed is None:
            self.notification_closed = any(
                e.kind == RunEventKind.TOOL_RESULT and (e.data.get("meta") or {}).get(NOTIFICATION_CLOSED)
                for e in self._events()
            )
        return self.notification_closed

    def _skill_tools(self) -> tuple[Tool, ...]:
        if self.skill_tools is not None:
            return self.skill_tools
        explicit = explicit_versions(self.run_obj)
        # ConnectorのToolと `skill` はいつも出す。一覧は発言を取り込むときに変わり、指定や定義では絞らない
        # （harness.md §7.5の2・§10.1・§10.2）
        if self.run_obj.kind == RunKind.SKILL_EDIT:
            # Skillの編集のRun：Skill管理のToolも出す。提案のToolは出さない（harness.md §10.9）。
            # 新しいSkillを作る依頼でだけ create_skill を出す
            tools = (*ALL_TOOLS, *CONNECTOR_TOOLS, SKILL, *SKILL_ADMIN_TOOLS, TEST_SKILL_DRAFT)
            if not ((self.run_obj.manifest or {}).get("fixed") or {}).get("skill_edit", {}).get("skill"):
                tools += (CREATE_SKILL,)
        elif self.run_obj.kind == RunKind.TASK_EDIT:
            # タスクの編集のRun：タスク管理のToolも出す（harness.md §10.10）
            tools = (*ALL_TOOLS, *CONNECTOR_TOOLS, SKILL, *TASK_ADMIN_TOOLS)
        elif tasks.is_task_run(self.run_obj):
            tools = self._task_run_tools()
        elif self.run_obj.kind == RunKind.EVALUATION:
            # Draftの評価のRun：評価するSkillを使うよう指示して動かす。Toolは絞らない（design.md §3.7.1）
            tools = (*ALL_TOOLS, *CONNECTOR_TOOLS)
            schema = next((v.output_schema for v in explicit if v.output_schema), None)
            if schema:
                tools += (make_submit_result_tool(schema),)
        else:
            tools = (*ALL_TOOLS, *CONNECTOR_TOOLS, SKILL, REQUEST_SKILL_EDIT)
        self.skill_tools = tools
        return tools

    def _task_run_tools(self) -> tuple[Tool, ...]:
        """タスクのRun：Toolは絞らず、タスクの範囲の一覧から `skill` で読み込める（authorization.md §5.4）。
        業務結果のSchemaはタスクのもの（なければ定義で指示したSkillのもの）"""
        tools = (*ALL_TOOLS, *CONNECTOR_TOOLS, SKILL)
        # 通知の書き方に従って、通知の文章と渡すファイルを決める（design.md §4.3）。通知Skillを固定していた頃に
        # 受け付けたRunも同じ
        entry = tasks.task_entry(self.run_obj)
        notification = bool(entry.get("notification_instructions") or entry.get("notification_skill"))
        if schema := tasks.output_schema(self.run_obj):
            tools += (make_submit_result_tool(schema, notification=notification),)
        if notification:
            tools += (PREPARE_NOTIFICATION,)
        if self.run_obj.is_task_fix:
            # 修正チャットでは、タスクを管理する人が答える。定義を直す提案をしても、作業の権限は増えない
            # （harness.md §7.5の5・§10.10）
            tools += (REQUEST_TASK_EDIT,)
        return tools

    @staticmethod
    def _tool_json(tool: Tool) -> dict[str, Any]:
        return {"name": tool.name, "description": tool.description, "parameters": tool.parameters}

    def _record_header(self, prompt: RunPrompt, events: list[RunEvent]) -> None:
        header = {"prompt": prompt.hash, "model_version": self.run_obj.model_version_id, "effort": self.run_obj.effort}
        last = next((e for e in reversed(events) if e.kind == RunEventKind.REQUEST_HEADER), None)
        if last is None or last.data != header:
            self._record(RunEventKind.REQUEST_HEADER, header)

    # --- モデルの呼出し ---

    def _call_model(self, request: ChatRequest, step: int, input_tokens: int) -> ModelResponse | None:
        """同じモデルで間をおいて再試行する。続かなければ、会話では切り替えを確かめ、タスクでは失敗にする"""
        adapter = self.adapter_factory(self.run_obj.model_version.connection)
        error: ProviderError | None = None
        for attempt, delay in enumerate((*RETRY_DELAYS, None)):
            try:
                return self._stream(adapter, request, step, input_tokens=input_tokens)
            except ProviderError as exc:
                error = exc
                if exc.context_overflow:
                    raise ContextOverflow() from exc
                if not exc.retryable or delay is None or isinstance(exc, limits.ConnectionBusy):
                    break
                # 待つ前に記録する（DeepSeek Harnessの方式）。待つ間もleaseを延ばす
                self._record(
                    RunEventKind.LLM_RETRY,
                    {"attempt": attempt + 1, "delay": delay, "error": exc.message, "status_code": exc.status_code},
                )
                self._wait(delay)
        assert error is not None
        self._handle_provider_failure(error)
        return None

    def _stream(
        self,
        adapter: ProviderAdapter,
        request: ChatRequest,
        step: int,
        *,
        input_tokens: int,
        purpose: UsagePurpose = UsagePurpose.STEP,
    ) -> ModelResponse:
        """モデルを1回呼ぶ。`input_tokens` は、途中で打ち切ったときの利用量の見積もりに使う。打ち切ったら
        WaitInterrupted"""
        response = ModelResponse()
        canceller = adapter.canceller = StreamCanceller()
        pending, last_flush = "", time.monotonic()
        sent = False
        try:
            with self._connection_slot(canceller) as check:
                sent = True
                for event in adapter.stream(request):
                    pending += response.add(event)
                    check()
                    self._check_streaming()
                    if canceller.cancelled and response.completed is None:
                        raise WaitInterrupted()
                    now = time.monotonic()
                    if pending and now - last_flush >= DELTA_INTERVAL:
                        self._notify_delta(step, pending)
                        pending, last_flush = "", now
        except ProviderError as exc:
            if sent and canceller.cancelled:
                self._record_stopped(response, step, input_tokens, purpose)
                raise WaitInterrupted() from exc
            if sent and (response.received or exc.maybe_processed):
                # 送った後に失敗した呼出しも課金されうるので、見積もりで記録する（design.md §9.5）
                self._record_usage(response, input_tokens, purpose, request_id=exc.request_id)
            if response.text or response.calls:
                # 途中まで届いた応答は、モデルに見せる履歴には入れない（harness.md §11.2）
                self._record(RunEventKind.ASSISTANT_ATTEMPT, {"step": step, "text": response.text})
            raise
        except WaitInterrupted:
            # 枠を待つ間にやめたときは、まだ送っていない
            if sent:
                self._record_stopped(response, step, input_tokens, purpose)
            raise
        finally:
            adapter.canceller = None
            canceller.close()
        if pending:
            self._notify_delta(step, pending)
        return response

    def _record_usage(
        self, response: ModelResponse, input_tokens: int, purpose: UsagePurpose, *, request_id: str = ""
    ) -> None:
        """確定しなかった応答（打ち切った・失敗した）の利用量。届いた利用量がなければ見積もりで記録する"""
        UsageLedger.record(
            run=self.run_obj,
            model_version=self.run_obj.model_version,
            purpose=purpose,
            usage=response.stopped_usage(input_tokens),
            request_id=request_id,
            subagent=self.subagent,
            is_estimated=response.usage is None,
        )

    def _record_stopped(self, response: ModelResponse, step: int, input_tokens: int, purpose: UsagePurpose) -> None:
        """応答を途中で打ち切った。利用量は、書く権利を失っていても（止められたサブエージェント等）記録する。
        途中までの文は、会話に残して次のRunの文脈にも入れる（Tool呼出しと推論の途中経過は捨てる。harness.md §11.2）"""
        self._record_usage(response, input_tokens, purpose)
        if purpose != UsagePurpose.STEP or not response.text.strip():
            return
        with self.run_obj.fenced(self.attempt) as run:
            RunEvent.record(
                run,
                RunEventKind.ASSISTANT_STOPPED,
                {"step": step, "text": response.text},
                comment=_("応答の途中で止めました。"),
                subagent=self.subagent,
            )
            # 答える人がいるRunだけ。タスクの結果と、対話の出口の報告には、途中までの文を出さない
            if self.subagent is None and run.is_interactive and not run.has_channel:
                self._post_reply(run, response.text, is_partial=True)

    @contextlib.contextmanager
    def _connection_slot(self, canceller: StreamCanceller) -> Iterator[Callable[[], None]]:
        """接続の上限の中で呼び出す。枠が空くまで待ち、呼出しの間はAttemptのleaseと枠の期限を延ばし、停止の依頼が
        あれば応答を打ち切る。返す関数は、その間にleaseを失っていれば LeaseLost"""
        holder = f"{self.run_obj.uid}:{self.attempt.pk}"
        connection = self.run_obj.model_version.connection
        with limits.connection_slot(connection, holder, sleep=self.sleep, on_wait=self._waiter()) as renew:
            last_beat = time.monotonic()

            def beat() -> None:
                nonlocal last_beat
                if time.monotonic() - last_beat >= HEARTBEAT_INTERVAL:
                    self.attempt.heartbeat()
                    renew()
                    last_beat = time.monotonic()
                if not canceller.cancelled and self._stop_streaming():
                    canceller.cancel()

            with limits.beating(beat, interval=min(STOP_INTERVAL, HEARTBEAT_INTERVAL)) as check:
                yield check

    def _waiter(self) -> Callable[[], None]:
        """枠を待つ間に呼ぶ関数。待つのをやめるなら WaitInterrupted"""
        last_beat: float | None = None

        def on_wait() -> None:
            nonlocal last_beat
            first = last_beat is None
            beat = last_beat is None or time.monotonic() - last_beat >= HEARTBEAT_INTERVAL
            if beat:
                self.attempt.heartbeat()
                last_beat = time.monotonic()
            # 待つ間に権限を失ったら、内容をモデルへ送らない
            if self._stop_waiting() or (beat and self._revoked()):
                raise WaitInterrupted()
            if first:
                self._record(RunEventKind.LLM_WAIT, {}, comment=_("モデルの接続が空くのを待っています。"))

        return on_wait

    def _stop_waiting(self) -> bool:
        status = Run.objects.filter(pk=self.run_obj.pk).values_list("status", flat=True).first()
        return status != RunStatus.RUNNING or self._attempt_over() or self._draining()

    def _check_streaming(self) -> None:
        """応答が届くたびの確認（サブエージェントの実行時間の上限。SubagentRunner）"""

    def _stop_streaming(self) -> bool:
        """応答の途中で打ち切るか。停止の依頼だけで打ち切り、ほかの理由は応答を受け終えた後の区切りで扱う。
        モデルの呼出しの間に、別のスレッドからも呼ぶ（self の状態を変えない）"""
        status = Run.objects.filter(pk=self.run_obj.pk).values_list("status", flat=True).first()
        return status == RunStatus.CANCELLING

    def _notify_delta(self, step: int, text: str) -> None:
        notify_delta(self.run_obj.uid, step, text)

    def _wait(self, seconds: float) -> None:
        """再試行の間をおく。停止の依頼があれば、待つのをやめる"""
        remaining, since_beat = seconds, 0.0
        while remaining > 0:
            chunk = min(remaining, STOP_INTERVAL)
            self.sleep(chunk)
            remaining -= chunk
            since_beat += chunk
            if since_beat >= HEARTBEAT_INTERVAL or remaining <= 0:
                self.attempt.heartbeat()
                since_beat = 0.0
            if self._stop_streaming():
                raise WaitInterrupted()

    def _handle_provider_failure(self, error: ProviderError) -> None:
        # モデルの切り替えはWebの画面でだけ答えられるので、対話の出口のあるタスクのRunでは尋ねずに失敗にする
        if not (error.retryable and self.run_obj.is_interactive and not self.run_obj.has_channel):
            self._fail(RunEndReason.PROVIDER, error.message)
            return
        holding = self._prepare_to_wait_for_user()
        with self.run_obj.fenced(self.attempt) as run:
            request_model_switch(run, error.message)
            run.set_status(RunStatus.WAITING_USER, comment=_("モデルの切り替えを確認しています。"))
            self._hold_or_end(holding)

    def _record_response(self, response: ModelResponse, purpose: UsagePurpose, *, images_sent: int = 0) -> None:
        completed = response.completed or Completed(StopReason.OTHER)
        usage = response.usage or Usage(0, 0)
        data = {
            "step": self.run_obj.step_count + 1,
            "text": response.text,
            "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in response.calls],
            "provider": provider_key(self.run_obj),
            "provider_state": response.provider_state,
            "usage": {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cached_input_tokens": usage.cached_input_tokens,
                "reasoning_tokens": usage.reasoning_tokens,
            },
            "stop_reason": completed.stop_reason,
            "request_id": completed.request_id,
            # 要求で送った画像の数。次の要求のtoken数の見積もりに使う（compaction.estimate_tokens()）
            "images_sent": images_sent,
        }
        with self.run_obj.fenced(self.attempt) as run:
            RunEvent.record(run, RunEventKind.ASSISTANT_MESSAGE, data, subagent=self.subagent)
            self._count_step(run)
            UsageLedger.record(
                run=run,
                model_version=self.run_obj.model_version,
                purpose=purpose,
                usage=usage,
                request_id=completed.request_id,
                subagent=self.subagent,
            )

    def _count_step(self, run: Run) -> None:
        """ステップ数はRun全体で数える（harness.md §4.4）。fenced() の中で呼ぶ"""
        Run.objects.filter(pk=run.pk).update(step_count=run.step_count + 1, updated=timezone.now())
        self.run_obj.step_count = run.step_count + 1

    # --- 最後の応答 ---

    def _handle_reply(self, response: ModelResponse) -> bool:
        stop = response.completed.stop_reason if response.completed else StopReason.OTHER
        if stop == StopReason.MAX_TOKENS:
            return self._nudge("Your previous response was cut off at the output limit. Continue in smaller pieces.")
        if not response.text.strip():
            return self._nudge("Your previous response was empty. Call a tool or write your reply to the user.")
        running = self._running_jobs()
        jobs_unreported = self.session.started and self.session.finished_unreported()
        if running or jobs_unreported or self._live_subagents() or subagents.unreported(self.run_obj):
            return self._reply_with_jobs(response.text, running)
        if self._result_missing():
            # 業務結果のSchemaがあるのに submit_result を呼ばなかった。1回だけ促す（harness.md §10.5）。
            # 追加の指示で確定した結果を取り消した後は、もう一度促してよい
            notices = [e for e in self._events() if e.kind == RunEventKind.CONTEXT]
            since = max((e.sequence for e in notices if e.data.get("result_reset")), default=0)
            if not any(e.data.get("result_required") for e in notices if e.sequence > since):
                self._record(RunEventKind.CONTEXT, {"text": RESULT_REQUIRED_NOTICE, "result_required": True})
                return True
            return self._finish_with_reply(
                response.text,
                RunStatus.FAILED,
                RunEndReason.NO_RESULT,
                error=_("Skillが決めた形の業務結果を、エージェントが確定しませんでした。"),
            )
        # 最後の応答の間に追加指示が届いていれば、終えずに取り込んで続ける（harness.md §10.4）
        return self._finish_with_reply(response.text, RunStatus.COMPLETED, RunEndReason.COMPLETED)

    def _running_jobs(self) -> list[Job]:
        return self.session.running_jobs(refresh=True) if self.session.started else []

    def _live_subagents(self) -> list[Subagent]:
        return list(Subagent.objects.filter(run=self.run_obj, status__in=subagents.LIVE_SUBAGENT_STATUSES))

    def _reply_with_jobs(self, text: str, running: list[Job]) -> bool:
        """親は動き終えたが、ジョブかサブエージェントが残っているか、応答を待つ間に終わったものをまだ見ていない。応答を
        会話に載せ、終わったものは次の区切りで知らせ（最後の確定は親が結果を見た後。design.md §5.3）、ジョブが動いて
        いればWorkerを手放さずに待ち、サブエージェントだけならWorkerを手放して待つ。タスクの実行は、終わる時点で
        ジョブとサブエージェントが残らない前提なので、待つか止めるかを1回だけ決めさせる（harness.md §8.3）"""
        live = self._live_subagents()
        if not running and not live:
            with self.run_obj.fenced(self.attempt) as run:
                self._post_reply(run, text)
            return True
        if self.run_obj.trigger != RunTrigger.CONVERSATION and not self.warned_running_jobs:
            self.warned_running_jobs = True
            items = [f"{j.job_id} ({j.description})" for j in running]
            items += [f"subagent {s.uid} ({s.description})" for s in live]
            self._record(RunEventKind.CONTEXT, {"text": RUNNING_JOBS_NOTICE.format(jobs=", ".join(items))})
            return True
        with self.run_obj.fenced(self.attempt) as run:
            self._post_reply(run, text)
            if run.status != RunStatus.RUNNING or self._instructed(run) or subagents.unreported(run):
                return True
            if running:
                run.set_status(RunStatus.WAITING_BACKGROUND, comment=_("裏で動いている作業を待っています。"))
                self.holding = True
                return False
        return self._release_for_subagents()

    def _release_for_subagents(self) -> bool:
        """サブエージェントだけを待つ。保存してWorkerを手放し、子が終わったら新しいAttemptで親を起こす（design.md
        §5.3）。答える人がいないRunでも、続きから動けるよう保存する（design.md §7.9）。保存の間に子が終わった・発言が
        届いた・子がいなくなったなら、手放さずに続ける（True）"""
        self._checkpoint(snapshot=True)
        with self.run_obj.fenced(self.attempt) as run:
            if (
                run.status != RunStatus.RUNNING
                or self._instructed(run)
                or subagents.unreported(run)
                or not subagents.live_count(run)
            ):
                return True
            run.set_status(RunStatus.WAITING_BACKGROUND, comment=_("裏で動いている作業を待っています。"))
            self.attempt.end()
        return False

    def _watch(self) -> bool:
        """親が動き終えた後、ジョブが動いている間は同じAttemptで見張る（design.md §5.3、harness.md §8.3）。
        親を起こすならTrue、Attemptを終えるならFalse"""
        if not self.holding:
            return False
        self.holding = False
        last_beat = time.monotonic()
        while True:
            beat = time.monotonic() - last_beat >= HEARTBEAT_INTERVAL
            if beat:
                self.attempt.heartbeat()
                last_beat = time.monotonic()
            run = self._refresh()
            if run.status == RunStatus.RUNNING:
                # 確認への回答。回答に付いた添付を、動いているSandboxの /workspace/input にも置く
                self.session.sync_inputs()
                return True
            if run.status == RunStatus.CANCELLING:
                self._finish_cancelled()
                return False
            if run.status == RunStatus.WAITING_BACKGROUND:
                if self._should_wake(run, beat):
                    return self._wake()
            elif run.status == RunStatus.WAITING_USER:
                if self._should_release(beat) and self._release():
                    return False
            else:
                raise LeaseLost(f"run={run.uid} status={run.status}")  # 回答期限切れ等。コンテナを片付ける
            self.session.serve_script_requests(timeout=WATCH_INTERVAL, limit=1)

    def _should_wake(self, run: Run, beat: bool) -> bool:
        """裏の作業を待つRunで、親を起こすか。続けられなくなったときと上限も、次の区切りで扱うので起こす"""
        if self._instructed(run) or self._attempt_over() or (beat and self._revoked()):
            return True
        if subagents.unreported(run):
            return True
        return bool(self.session.finished_unreported()) or not self._running_jobs()

    def _wake(self) -> bool:
        with self.run_obj.fenced(self.attempt) as run:
            if run.status == RunStatus.WAITING_BACKGROUND:
                run.set_status(RunStatus.RUNNING, comment=_("裏の作業の続きを始めます。"))
        return True

    def _should_release(self, beat: bool) -> bool:
        """確認待ちのRunで、Workerを手放すか。上限に達した・続けられなくなったときは、ジョブを止めて手放す（続けられ
        ないことは回答の後の区切りで扱う）"""
        return not self._running_jobs() or self._attempt_over() or (beat and self._revoked() is not None)

    def _release(self) -> bool:
        """確認待ちのまま、保存してWorkerを手放す。保存の間に回答や停止が届いていればFalse（見張りへ戻る）"""
        self._checkpoint()
        with self.run_obj.fenced(self.attempt) as run:
            if run.status != RunStatus.WAITING_USER:
                return False
            self.attempt.end()
        return True

    def _prepare_to_wait_for_user(self) -> bool:
        """確認待ちへ移る前に。ジョブが動いていれば止めずに見張るのでTrue、動いていなければ保存してFalse"""
        if self._running_jobs():
            return True
        self._checkpoint()
        return False

    def _hold_or_end(self, holding: bool) -> None:
        """確認待ちへ移るのと同じtransactionで呼ぶ。Workerを手放すならAttemptを終える（回答はコミットの直後にも届き、
        終わっていないAttemptがあると同じAttemptの続きとして受け付けるため）"""
        self.holding = holding
        if not holding:
            self.attempt.end()

    def _result_missing(self) -> bool:
        """業務結果のSchemaがあるRunで、まだ submit_result で確定していない"""
        return any(t.name == SUBMIT_RESULT for t in self.tools) and self.run_obj.result is None

    def _nudge(self, text: str) -> bool:
        self.nudges += 1
        if self.nudges > MAX_NUDGES:
            self._fail(RunEndReason.REPEATED_ERRORS, _("モデルの応答が繰り返し不完全でした。"))
            return False
        self._record(RunEventKind.CONTEXT, {"text": text})
        return True

    def _finish_with_reply(self, text: str, status: RunStatus, end_reason: RunEndReason, *, error: str = "") -> bool:
        """応答を会話に載せてRunを終える。完了の前に追加指示が届いていれば、終えずにTrue（続ける）を返す"""
        if status == RunStatus.COMPLETED:
            # Attemptを抜けないのに保存してジョブを止めないよう、先に確かめる
            with self.run_obj.fenced(self.attempt) as run:
                if self._instructed(run):
                    self._post_reply(run, text)
                    return True
        self._checkpoint()
        with self.run_obj.fenced(self.attempt) as run:
            self._post_reply(run, text)
            if status == RunStatus.COMPLETED and self._instructed(run):
                return True
            if status == RunStatus.COMPLETED and (missing := self._missing_result_files(run)):
                # 業務結果が指すファイルを成果物として回収できなかった（回収の上限を超えた等）。出口へ渡す成果物が
                # 黙って欠けないよう、完了にしない（harness.md §10.5）
                logger.warning("run %s: result files were not collected: %s", run.uid, missing)
                status, end_reason = RunStatus.FAILED, RunEndReason.NO_RESULT
                error = _("業務結果が指すファイルを、成果物として回収できませんでした：%(paths)s") % {
                    "paths": "、".join(missing[:5])
                }
            if status != RunStatus.COMPLETED:
                error = error or str(end_reason.label)
            self._record_jobs_at_end(run)
            run.set_status(status, end_reason=end_reason, error=error)
        return False

    @staticmethod
    def _post_reply(run: Run, text: str, *, is_partial: bool = False) -> None:
        if not text.strip():
            return
        ConversationMessage.objects.create(
            conversation_id=run.conversation_id, run=run, role=MessageRole.AGENT, body=text, is_partial=is_partial
        )
        type(run.conversation).objects.filter(pk=run.conversation_id).update(last_posted=timezone.now())

    @staticmethod
    def _instructed(run: Run) -> bool:
        """取り込んでいない追加指示がある"""
        return UserInstruction.objects.filter(
            run=run, kind=InstructionKind.CURRENT, state=InstructionState.RECEIVED
        ).exists()

    def _missing_result_files(self, run: Run) -> list[str]:
        """業務結果のファイルの項目が指すのに、完了時に成果物として渡せないファイル。完了の前の回収（_checkpoint()）
        の後に呼ぶ"""
        tool = next((t for t in self.tools if t.name == SUBMIT_RESULT), None)
        if tool is None or run.result is None:
            return []

        def collected(path: str) -> str | None:
            artifact = Artifact.objects.latest_output(
                run.conversation_id, path, run=run if run.isolated_workspace else None
            )
            return artifact.sha256 if artifact else None

        return missing_files(original_schema(tool), run.result, self.workspace_outputs, collected)

    def _finish_cancelled(self) -> None:
        # 停止を優先する。Workspaceを保存できなくても止める（design.md §7.9）
        self._checkpoint(required=False)
        with self.run_obj.fenced(self.attempt) as run:
            ToolInvocation.objects.filter(
                run=run, subagent__isnull=True, status__in=(ToolStatus.REQUESTED, ToolStatus.RUNNING)
            ).update(status=ToolStatus.CANCELLED, ended=timezone.now())
            self._record_jobs_at_end(run)
            self._end_cancelled(run)

    def _end_cancelled(self, run: Run) -> None:
        """停止中のRunで、親が止まった。サブエージェントが動いていれば、全部止まったことを確かめてから停止済みにする
        （最後に止まった子が移す。design.md §5.3）"""
        self.attempt.end()
        run.settle_cancelling()

    def _fail(self, end_reason: RunEndReason, message: str) -> None:
        self._checkpoint(required=False)
        with self.run_obj.fenced(self.attempt) as run:
            self._record_jobs_at_end(run)
            if run.status == RunStatus.CANCELLING:
                self._end_cancelled(run)
            else:
                run.set_status(RunStatus.FAILED, end_reason=end_reason, error=message)

    # --- Sandbox ---

    def _checkpoint(self, *, required: bool = True, snapshot: bool | None = None) -> None:
        """Workerを手放す前に、ジョブを止めてWorkspaceを保存する（design.md §7.9）。Sandboxを使っていなければ
        何もしない。答える人がいないRunは続きがないので、成果物の回収だけを行う。

        保存できなければ、待ち・完了にはせず、Sandboxの障害として別のAttemptでやり直す（required）
        """
        try:
            saved = self.session.suspend(snapshot=self.run_obj.is_interactive if snapshot is None else snapshot)
        except SandboxUnavailable:
            if required:
                raise
            logger.warning("run %s: cannot save the workspace", self.run_obj.uid, exc_info=True)
            return
        self.last_saved = saved
        if saved is None:
            self.workspace_outputs = {}
            return
        self.workspace_outputs = saved.present
        with self.run_obj.fenced(self.attempt) as run:
            checkpoint = None
            if saved.snapshot is not None:
                sequence = RunEvent.objects.filter(run=run).aggregate(last=Max("sequence"))["last"] or 0
                checkpoint = Checkpoint.objects.create(
                    run=run,
                    attempt=self.attempt,
                    sequence=sequence,
                    storage=saved.backend_id,
                    key=saved.snapshot.key,
                    size=saved.snapshot.size,
                    sha256=saved.snapshot.sha256,
                    stopped_jobs=saved.stopped,
                    finished_jobs=saved.finished,
                )
            # /workspace/output のファイルは、利用者が会話の画面から取得できる成果物にする（design.md §7.4）
            for saved_file in saved.outputs:
                Artifact.create_output(run, saved_file.path, BlobObject.register(saved_file.stored, saved.backend_id))
        if checkpoint is not None:
            Checkpoint.discard_older(checkpoint, restored=self.session.restored)

    def _sandbox_failure(self, error: SandboxUnavailable) -> None:
        """Sandboxを起動できない・失われた。やり直せるなら別のAttemptで（harness.md §4.3の retry_wait）"""
        if not error.retryable:
            self._fail(RunEndReason.SANDBOX, _("コマンドを動かす環境を使えません。基盤管理者に問い合わせてください。"))
            return
        out_of_memory = self.session.out_of_memory()
        failure = f"{OUT_OF_MEMORY_FAILURE}: {error}" if out_of_memory else f"sandbox: {error}"
        with self.run_obj.fenced(self.attempt) as run:
            ExecutionAttempt.objects.filter(pk=self.attempt.pk).update(ended=timezone.now(), failure=failure[:1000])
            if run.status == RunStatus.WAITING_USER:
                return  # 確認を残す。回答が来たら最後の保存から始め、失われたものを知らせる（design.md §5.3）
            if run.status == RunStatus.CANCELLING:
                run.settle_cancelling()
                return
            failures = (
                run.attempts.filter(subagent__isnull=True).exclude(failure="").exclude(failure="superseded").count()
            )
            if failures >= MAX_ATTEMPTS:
                if out_of_memory:
                    error_text = _("コマンドがメモリの上限を超えて、コマンドを動かす環境が繰り返し止まりました。")
                else:
                    error_text = _("コマンドを動かす環境が繰り返し失われました。")
                run.set_status(RunStatus.FAILED, end_reason=RunEndReason.SANDBOX, error=error_text)
                return
            run.set_status(RunStatus.RETRY_WAIT, comment=_("コマンドを動かす環境が使えなくなったので、やり直します。"))
            run.set_status(RunStatus.QUEUED)
            enqueue_run(run)

    def _file_version(self, path: str) -> str | None:
        """読んだ・書いたファイルの最後の版（harness.md §7.8）。今のWorkspaceに当てはまる記録だけを使う：
        このAttemptの記録と、戻したCheckpoint（このRunのもの）の時点までの記録"""
        restored = self.session.restored
        limit = restored.sequence if restored is not None and restored.run_id == self.run_obj.pk else 0
        results = RunEvent.objects.filter(
            run=self.run_obj, subagent=self.subagent, kind=RunEventKind.TOOL_RESULT
        ).order_by("-sequence")
        for sequence, data in results.values_list("sequence", "data").iterator():
            if limit < sequence <= self.start_sequence:
                continue
            file = (data.get("value") or {}).get("file") if isinstance(data.get("value"), dict) else None
            if file and file.get("path") == path and not data.get("is_error"):
                return file["sha256"]
        return None

    def _interrupted(self) -> bool:
        """取消・追加指示が届いた。長く待つTool（shell）は待つのをやめて、区切りへ戻る"""
        status = Run.objects.filter(pk=self.run_obj.pk).values_list("status", flat=True).first()
        if status == RunStatus.CANCELLING or self._attempt_over():
            return True
        return UserInstruction.objects.filter(
            run=self.run_obj, kind=InstructionKind.CURRENT, state=InstructionState.RECEIVED
        ).exists()

    # --- Tool ---

    def _execute_calls(self, calls: list[ToolCall]) -> bool:
        """モデルが返した順に実行する。並べてよい呼出しが続く間は1つの組にして並べて実行し、組と組の間を
        安全な区切りとして確かめる（harness.md §4.2・§7.6）"""
        tools = {t.name: t for t in self.tools}
        index = 0
        while index < len(calls):
            call = calls[index]
            rest = calls[index + 1 :]
            if index > 0:
                interrupted = self._between_calls(calls[index:])
                if interrupted is not None:
                    return interrupted
            tool = tools.get(call.name)
            if tool is PREPARE_NOTIFICATION and self.notification_closed:
                tool = None  # 同じ応答の中で、繰り返して止めた後の呼出し（_with_repeat_notice()）は実行しない
            if tool is None:
                self._record_tool_result(call.id, call.name, ToolResult.error(_unknown_tool(call.name, tools)))
                index += 1
                continue
            group = self._concurrent_group(calls[index:], tools)
            if len(group) > 1:
                self._run_group([(tools[c.name], c) for c in group])
                index += len(group)
                continue
            if tool.alone and len(calls) > 1 and index < len(calls) - 1:
                result = self._run_tool(tool, call)
                if result.waits_for_user:
                    return self._wait_for_user(call, rest)
                self._close_calls(rest, "Not executed: this tool must be called alone. Call the others again.")
                return True
            result = self._run_tool(tool, call)
            if result.waits_for_user:
                return self._wait_for_user(call, rest)
            index += 1
        return True

    @staticmethod
    def _concurrent_group(calls: list[ToolCall], tools: dict[str, Tool]) -> list[ToolCall]:
        group: list[ToolCall] = []
        for call in calls[:MAX_PARALLEL]:
            tool = tools.get(call.name)
            if tool is None or tool.alone or not tool.concurrent(call.arguments):
                break
            group.append(call)
        return group or calls[:1]

    def _run_group(self, pairs: list[tuple[Tool, ToolCall]]) -> None:
        """並べて実行する。DBへの書込み（呼出しの記録・結果の記録・Sandboxの起動）はこのスレッドで行い、
        別のスレッドではToolの実行（Sandboxの補助コマンド）だけを行う。結果はモデルが返した順に記録する"""
        # 引数の誤りもその位置のまま、モデルが返した順に記録する
        prepared: list[tuple[Tool, ToolCall, ToolInvocation | None, ToolResult | None]] = []
        for tool, call in pairs:
            problem = tool.validate(call.arguments)
            if problem:
                prepared.append((tool, call, None, ToolResult.error(problem)))
            else:
                prepared.append((tool, call, self._start_invocation(call), None))
        if any(tool.needs_sandbox and invocation for tool, _call, invocation, _error in prepared):
            self.session.ensure()
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL, thread_name_prefix="tool") as pool:
            futures = [
                pool.submit(self._execute, tool, call, invocation) if invocation is not None else None
                for tool, call, invocation, _error in prepared
            ]
            # 待つ間もleaseを延ばす。別のスレッドはDBに触らないので、ここで延ばす
            pending = {f for f in futures if f is not None}
            while pending:
                _done, pending = wait(pending, timeout=HEARTBEAT_INTERVAL)
                if pending:
                    self.attempt.heartbeat()
            results = [future.result() if future is not None else None for future in futures]
        for (tool, call, invocation, error), result in zip(prepared, results, strict=True):
            if invocation is None or result is None:
                assert error is not None
                self._record_tool_result(call.id, call.name, self._with_repeat_notice(call, error), ToolStatus.FAILED)
            else:
                self._finish_tool(tool, call, invocation, result)

    def _between_calls(self, remaining: list[ToolCall]) -> bool | None:
        """取消・追加指示が届いていれば、残りの呼出しを閉じる。続けてよければNone"""
        self.attempt.heartbeat()
        run = self._refresh()
        if run.status == RunStatus.CANCELLING:
            self._close_calls(remaining, "Not executed: the user cancelled the work.")
            self._finish_cancelled()
            return False
        if revoked := self._revoked():
            # 1つの応答の残りの呼出しも、続けられなくなったら実行しない
            self._close_calls(remaining, "Not executed: this work can no longer continue.")
            self._fail(*revoked)
            return False
        pending = UserInstruction.objects.filter(
            run=run, kind=InstructionKind.CURRENT, state=InstructionState.RECEIVED
        ).exists()
        if pending:
            tools = {t.name: t for t in self.tools}
            writes = [c for c in remaining if (t := tools.get(c.name)) is None or t.effect != Effect.READ]
            reads = [c for c in remaining if c not in writes]
            for read in reads:
                tool = tools[read.name]
                self._run_tool(tool, read)
            self._close_calls(
                writes, "Not executed: a new instruction from the user arrived. Read it, then call again if needed."
            )
            return True
        return None

    def _run_tool(self, tool: Tool, call: ToolCall) -> ToolResult:
        problem = tool.validate(call.arguments)
        if problem:
            result = ToolResult.error(problem)
            self._record_tool_result(call.id, call.name, self._with_repeat_notice(call, result), ToolStatus.FAILED)
            return result
        invocation = self._start_invocation(call)
        return self._finish_tool(tool, call, invocation, self._execute(tool, call, invocation))

    def _start_invocation(self, call: ToolCall) -> ToolInvocation:
        """実行の前に記録する。再開で同じ呼出しを実行し直すときは、同じ行を使う（harness.md §11.1）"""
        with self.run_obj.fenced(self.attempt) as run:
            invocation, _created = ToolInvocation.objects.update_or_create(
                run=run,
                subagent=self.subagent,
                call_id=call.id,
                defaults={
                    "attempt": self.attempt,
                    "name": call.name,
                    "arguments": call.arguments,
                    "status": ToolStatus.RUNNING,
                },
            )
        return invocation

    def _execute(self, tool: Tool, call: ToolCall, invocation: ToolInvocation) -> ToolResult:
        """Toolを実行する。並べて実行するときは別のスレッドで呼ばれるので、ここではDBに書かない"""
        context = ToolContext(
            self.run_obj,
            self.attempt,
            call,
            invocation=invocation.uid,
            session=self.session,
            file_version=self._file_version,
            interrupted=self._interrupted,
            exposed=frozenset(t.name for t in self.tools),
            subagent=self.subagent,
        )
        owner = threading.get_ident() == self.owner_thread
        if owner:
            self.current_call_id = call.id
        try:
            result = tool.execute(call.arguments, context)
            if tool.needs_sandbox:
                _spill_large(context, tool.name, result)
            if context.spilled:
                result = replace(result, meta={**result.meta, "spilled": context.spilled})
            return result
        except (LeaseLost, SandboxUnavailable):
            raise
        except Exception as exc:
            logger.exception("run %s: tool %s failed", self.run_obj.uid, call.name)
            return ToolResult.error(f"The tool failed: {type(exc).__name__}. Try a different approach.")
        finally:
            if owner:
                self.current_call_id = ""

    def _finish_tool(self, tool: Tool, call: ToolCall, invocation: ToolInvocation, result: ToolResult) -> ToolResult:
        if result.waits_for_user:
            ToolInvocation.objects.filter(pk=invocation.pk).update(value=result.value)
            return result
        if tool.needs_sandbox and (notice := self.session.take_notice()):
            result = replace(result, content=(TextPart(self._sandbox_notice(notice)), *result.content))
        status = ToolStatus.FAILED if result.is_error else ToolStatus.SUCCEEDED
        self._record_tool_result(call.id, call.name, self._with_repeat_notice(call, result), status, invocation)
        return result

    def _with_repeat_notice(self, call: ToolCall, result: ToolResult) -> ToolResult:
        """同じ呼出し・同じエラーの繰返しに注意を添え、続けば止める（harness.md §11.3）"""
        key = f"{call.name}:{json.dumps(call.arguments, sort_keys=True, ensure_ascii=False)}"
        self.repeats[key] = self.repeats.get(key, 0) + 1 if key == self.last_call_key else 1
        self.last_call_key = key
        error_key = f"{call.name}:{result.content}" if result.is_error else ""
        self.error_repeats = self.error_repeats + 1 if error_key and error_key == self.last_error_key else 1
        self.last_error_key = error_key
        if self.repeats[key] >= REPEAT_STOP or (error_key and self.error_repeats >= REPEAT_STOP):
            if call.name == PREPARE_NOTIFICATION.name:
                # 通知の文章を作れないだけで業務を失敗にしない。このRunではもう出さず、前に決めた候補か標準の形で
                # 送る（design.md §4.3）。記録に印を残し、別のAttemptでも出さない
                self.notification_closed = True
                text = NOTIFICATION_GIVE_UP if result.is_error else NOTIFICATION_DONE
                return replace(result, content=(TextPart(text),), meta={**result.meta, NOTIFICATION_CLOSED: True})
            raise RepeatedErrors()
        notice = ""
        if self.repeats[key] >= REPEAT_WARN:
            notice = REPEAT_NOTICE
        elif error_key and self.error_repeats >= REPEAT_WARN:
            notice = SAME_ERROR_NOTICE
        if not notice:
            return result
        if any(not isinstance(p, TextPart) for p in result.content):
            # 画像等があれば、部品の並び（PDFのページの見出しと画像の対応）を保ったまま末尾に足す
            return replace(result, content=(*result.content, TextPart(notice.lstrip())))
        text = "".join(p.text for p in result.content if isinstance(p, TextPart)) + notice
        return replace(result, content=(TextPart(text),))

    def _record_tool_result(
        self,
        call_id: str,
        name: str,
        result: ToolResult,
        status: ToolStatus = ToolStatus.FAILED,
        invocation: ToolInvocation | None = None,
    ) -> None:
        data = {
            "call_id": call_id,
            "name": name,
            "content": parts_to_json(result.content),
            "is_error": result.is_error,
            "value": result.value,
            "meta": result.meta,
        }
        with self.run_obj.fenced(self.attempt) as run:
            RunEvent.record(run, RunEventKind.TOOL_RESULT, data, subagent=self.subagent)
            if invocation is not None:
                ToolInvocation.objects.filter(pk=invocation.pk).update(
                    status=status, value=result.value, ended=timezone.now()
                )
            elif status == ToolStatus.UNKNOWN:
                ToolInvocation.objects.filter(run=run, subagent=self.subagent, call_id=call_id).update(
                    status=status, ended=timezone.now()
                )

    def _close_calls(self, calls: list[ToolCall], text: str) -> None:
        for call in calls:
            self._record_tool_result(call.id, call.name, ToolResult.error(text), ToolStatus.CANCELLED)

    def _wait_for_user(self, call: ToolCall, rest: list[ToolCall]) -> bool:
        """ask_user・request_skill_edit・request_task_edit・test_skill_draft の結果は記録せずにWAITING_USERにする。
        ジョブが動いていれば同じAttemptで見張り、動いていなければAttemptを終える（harness.md §10.3・§10.9・§10.10）"""
        self._close_calls(rest, "Not executed: waiting for the user's answer. Call again after the answer if needed.")
        invocation = ToolInvocation.objects.get(run=self.run_obj, subagent__isnull=True, call_id=call.id)
        holding = self._prepare_to_wait_for_user()
        with self.run_obj.fenced(self.attempt) as run:
            # 確認の作成とWAITING_USERへの遷移を同じtransactionで行う。途中でleaseを失っても、
            # 答えられない確認だけが残ることはない
            value = invocation.value or {}
            clarification = ClarificationRequest.objects.create(
                run=run,
                kind=value.get("kind", ClarificationKind.QUESTION),
                tool_call_id=call.id,
                questions=value["questions"],
                context=value.get("context", {}),
                expires=timezone.now() + CLARIFICATION_TTL,
            )
            ToolInvocation.objects.filter(pk=invocation.pk).update(value={"clarification": clarification.uid})
            requested = RunEvent.record(
                run,
                RunEventKind.CLARIFICATION_REQUESTED,
                {"clarification": clarification.uid, "kind": clarification.kind, "questions": clarification.questions},
            )
            if run.has_channel and clarification.kind == ClarificationKind.QUESTION:
                # 対話の出口のスレッドへ質問を送る。WAITING_USERと同じtransactionで配信を作る（design.md §4.7）
                queue_question(run, requested, clarification)
            if clarification.kind == ClarificationKind.EVALUATION:
                # 評価が先に終わっていれば、ここで結果を返す（harness.md §10.9）
                evaluation = SkillEvaluation.objects.get(uid=clarification.context["evaluation"])
                transaction.on_commit(partial(deliver_evaluation, evaluation.pk))
                run.set_status(RunStatus.WAITING_USER, comment=_("Draftの評価を待っています。"))
            else:
                run.set_status(RunStatus.WAITING_USER, comment=_("確認をお願いしています。"))
            self._hold_or_end(holding)
        return False

    # --- 圧縮 ---

    def _reduce(self, system: str, items: list[Item]) -> bool | None:
        """閾値を超えた文脈を、安い手段から順に縮める（harness.md §9.1）。続けるならTrue。縮められないまま
        モデルを呼ぶならNone"""
        if self._trim(items):
            return True
        if self.summary_disabled:
            return None
        return self._compact(system, items)

    def _trim(self, items: list[Item]) -> bool:
        """古いTool結果を先頭と末尾だけに置き換える（段階2）。置き換えたらTrue"""
        trims = compaction.choose_trims(items)
        if not trims:
            return False
        self._record(RunEventKind.COMPACTION, {"kind": TRIM, "results": trims})
        return True

    def _compact(self, system: str, items) -> bool:
        chosen = compaction.choose_range(items)
        if chosen is None:
            self._fail(RunEndReason.CONTEXT, _("会話が長すぎて、モデルの文脈に収まりません。"))
            return False
        history = [i.message for i in items if chosen.start <= i.sequence <= chosen.end]
        version = self.run_obj.model_version
        request = ChatRequest(
            model=version.model_name,
            messages=compaction.summary_request_messages(system, history),
            tools=[t.definition() for t in self.tools],
            max_output_tokens=min(version.max_output_tokens, 8_000),
            effort=self.run_obj.effort or None,
            tool_choice=ToolChoice.NONE,
            use_cache=version.supports_prompt_caching,
            reasoning=version.supports_reasoning,
        )
        input_tokens = sum(len(m.text) for m in request.messages)
        estimate = estimate_cost(version, input_tokens)
        try:
            reservation = budgets.reserve(self.run_obj, self.attempt, estimate)
        except budgets.BudgetExhausted as exc:
            reason = budget_end_reason(exc)
            self._fail(reason, budget_error(self.run_obj, reason))
            return False
        try:
            try:
                response = self._stream(
                    self.adapter_factory(version.connection),
                    request,
                    self.run_obj.step_count,
                    input_tokens=input_tokens,
                    purpose=UsagePurpose.COMPACTION,
                )
            except limits.ConnectionBusy as exc:
                # 待ち直せば圧縮できるので、ほかの呼出しと同じく扱う
                self.compacted_for_overflow = False
                self._handle_provider_failure(exc)
                return False
            except ProviderError as exc:
                self._fail(RunEndReason.CONTEXT, exc.message)
                return False
            # 置き換える文（利用者の発言の引用を含む）が元より大きければ、縮めた意味がないので採用しない
            text = compaction.summary_text(response.text, chosen.user_texts) if response.text.strip() else ""
            original = sum(output.estimate_tokens(m.text) for m in history)
            summarized = bool(text) and output.estimate_tokens(text) < original
            with self.run_obj.fenced(self.attempt) as run:
                if summarized:
                    RunEvent.record(
                        run,
                        RunEventKind.COMPACTION,
                        {
                            "from": chosen.start,
                            "to": chosen.end,
                            "text": text,
                            # 次の圧縮で、この原文の引用を引き継ぐ
                            "quotes": chosen.user_texts,
                        },
                        subagent=self.subagent,
                    )
                UsageLedger.record(
                    run=run,
                    model_version=version,
                    purpose=UsagePurpose.COMPACTION,
                    usage=response.usage or Usage(0, 0),
                    request_id=response.completed.request_id if response.completed else "",
                    subagent=self.subagent,
                )
        finally:
            # 利用量を記録してから予約を消す（その間に別のRunが予約しても、この呼出しの分を数える）
            budgets.settle(reservation)
        if not summarized:
            # このAttemptでは要約をやめ、置き換えまでで続ける（harness.md §9.4）
            logger.warning("run=%s: the summary was empty or not smaller; no more summaries", self.run_obj.uid)
            self.summary_disabled = True
        return True


def _spill_large(context: ToolContext, name: str, result: ToolResult) -> None:
    """上限を超えなくても大きい結果は、後で古いTool結果を置き換えたときに読み直せるよう全体を退避しておく
    （harness.md §7.7・§9.1）。失敗しても結果はそのまま返す"""
    # 退避済みの結果と、上限で切った後の文しかない結果は除く
    if name in compaction.NOT_TRIMMED or context.spilled or context.truncated:
        return
    text = "".join(p.text for p in result.content if isinstance(p, TextPart))
    if output.estimate_tokens(text) <= compaction.TRIM_MIN_TOKENS:
        return
    try:
        path, _complete = output.spill(context, text)
    except LeaseLost:
        raise
    except Exception:
        logger.warning("tool %s: could not save the full output", name, exc_info=True)
        return
    if path:
        context.spilled.append(path)


def _record_saved_jobs(run: Run, jobs: list[dict[str, Any]], checkpoint: str) -> None:
    """保存した終わったジョブ（Suspended.finished）を記録に書く。`checkpoint` はCheckpointから知らせるときの印"""
    marker = {"finished_jobs": checkpoint} if checkpoint else {}
    for job in jobs:
        if job["reported"]:
            # 終わったことはもう知らせた。読んでいない出力の場所だけを伝える
            place = job["output"] or "nowhere: it could not be saved in the sandbox"
            text = f"[The unread output of background job {job['job_id']} ({job['description']}) is {place}.]"
            RunEvent.record(run, RunEventKind.CONTEXT, {"text": text, **marker})
            continue
        outcome = _job_outcome(job["stopped"], job["exit_code"], job["timeout_seconds"])
        where = (
            f"Its output since your last read is in {job['output']}."
            if job["output"]
            else "Its output could not be saved in the sandbox."
        )
        RunEvent.record(
            run,
            RunEventKind.JOB_FINISHED,
            {
                "job_id": job["job_id"],
                "exit_code": job["exit_code"],
                "stopped": job["stopped"],
                "text": (
                    f"[Background job {job['job_id']} ({job['description']}) {outcome} while the work was paused. "
                    f"{where}]"
                ),
                **marker,
            },
            comment=_job_comment(job["description"], job["stopped"], job["exit_code"]),
        )


def _job_outcome(stopped: str, exit_code: int | None, timeout_seconds: int) -> str:
    if stopped == "timeout":
        return f"was stopped because it exceeded the time limit of {timeout_seconds} seconds"
    if stopped:
        return "was stopped"
    return f"finished with exit code {exit_code}"


def _job_comment(description: str, stopped: str, exit_code: int | None) -> str:
    if stopped == "timeout":
        return _("%(description)s（実行時間の上限で停止）") % {"description": description}
    if stopped:
        return _("%(description)s（停止）") % {"description": description}
    return _("%(description)s（終了コード %(code)s）") % {"description": description, "code": exit_code}


def _unknown_tool(name: str, tools: dict[str, Tool]) -> str:
    import difflib  # noqa: PLC0415  知らないToolの名前のときだけ使う

    close = difflib.get_close_matches(name, list(tools), n=3)
    hint = f" Did you mean: {', '.join(close)}?" if close else ""
    return f'No tool named "{name}" is available.{hint} Use a tool from the available tool list.'
