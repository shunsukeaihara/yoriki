"""記録の保持期限のテスト（design.md §8）：Draftの評価のRunの会話（`cleanup_evaluation_sessions`）と画面の通知
（`cleanup_notifications`）"""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.utils import timezone

from artifact.factories import ArtifactFactory
from artifact.models import Artifact
from conversation.factories import ConversationFactory
from conversation.models import Conversation, ConversationPurpose
from delivery.cleanup import NOTIFICATION_DAYS, cleanup_notifications
from delivery.models import Notification, NotificationEvent
from skill.factories import SkillFactory
from skill.models import EvaluationResultState, EvaluationStatus, SkillEvaluation, SkillEvaluationResult
from task.factories import TaskDefinitionFactory
from usage.factories import UsageLedgerFactory
from user.factories import UserFactory

from .factories import RunFactory
from .models import Run, RunStatus
from .purge import EVALUATION_SESSION_DAYS, purge_finished_evaluations

pytestmark = pytest.mark.django_db


def days_ago(days: float):
    return timezone.now() - timedelta(days=days)


def evaluation_run(*, finished_days_ago: float | None, status=RunStatus.COMPLETED) -> SkillEvaluationResult:
    """評価のRunの会話1つと、その評価・結果。`finished_days_ago` が None なら評価は終わっていない"""
    conversation = ConversationFactory.create(purpose=ConversationPurpose.EVALUATION)
    run = RunFactory.create(conversation=conversation, status=status)
    created = days_ago(EVALUATION_SESSION_DAYS + 30)
    Run.objects.filter(pk=run.pk).update(created=created, finished=created + timedelta(minutes=5))
    ArtifactFactory.create(conversation=conversation, run=run, path="case.txt")
    skill = SkillFactory.create()
    evaluation = SkillEvaluation.objects.create(
        skill=skill,
        draft_uid="d" * 22,
        draft_revision=1,
        model_version=run.model_version,
        requested_by=conversation.owner,
        status=EvaluationStatus.RUNNING if finished_days_ago is None else EvaluationStatus.FINISHED,
        finished=None if finished_days_ago is None else days_ago(finished_days_ago),
    )
    return SkillEvaluationResult.objects.create(
        evaluation=evaluation,
        order=1,
        case_name="請求書",
        case_updated=created,
        draft_run=run,
        state=EvaluationResultState.DONE,
        draft_check={"completed": True, "passed": True, "reply": "確認しました"},
        passed=True,
    )


def session(result: SkillEvaluationResult) -> int:
    """結果のDraftの側のRunの会話"""
    assert result.draft_run is not None
    return result.draft_run.conversation_id


def test_evaluation_sessions_are_purged_ninety_days_after_the_evaluation():
    old = evaluation_run(finished_days_ago=EVALUATION_SESSION_DAYS + 1)
    old_conversation = session(old)
    assert old.draft_run is not None
    UsageLedgerFactory.create(run=old.draft_run, cost=Decimal("0.25"))
    UsageLedgerFactory.create(run=old.draft_run, cost=Decimal("0.05"), is_estimated=True)
    recent = evaluation_run(finished_days_ago=EVALUATION_SESSION_DAYS - 1)
    running = evaluation_run(finished_days_ago=None)
    # 評価のものでない会話は触らない
    chat = RunFactory.create(conversation=ConversationFactory.create())

    result = purge_finished_evaluations()

    assert result.sessions[ConversationPurpose.EVALUATION] == 1
    assert not Conversation.objects.filter(pk=old_conversation).exists()
    assert not Artifact.objects.filter(conversation_id=old_conversation).exists()
    # 結果の行は画面に出す内容ごと残り、Runへの参照だけが空になる
    old.refresh_from_db()
    assert old.draft_run is None
    assert old.passed is True
    assert old.draft_check["reply"] == "確認しました"
    # 検証の前に止めたケースのために、Runの状態も写す
    assert old.draft_status == RunStatus.COMPLETED.label
    # 評価の結果の画面に出す利用額も写す（design.md §9.4）
    assert (old.draft_cost, old.draft_cost_estimated) == (Decimal("0.3"), True)
    assert old.base_cost is None
    for kept in (recent, running):
        assert Conversation.objects.filter(pk=session(kept)).exists()
    assert Run.objects.filter(pk=chat.pk).exists()


def test_unfinished_runs_are_deferred():
    result = evaluation_run(finished_days_ago=EVALUATION_SESSION_DAYS + 1, status=RunStatus.RUNNING)

    purged = purge_finished_evaluations()

    assert purged.deferred == 1
    assert Conversation.objects.filter(pk=session(result)).exists()


def test_evaluation_command(capsys):
    old = evaluation_run(finished_days_ago=EVALUATION_SESSION_DAYS + 1)

    call_command("cleanup_evaluation_sessions", "--dry-run")
    assert "評価の会話: 1件が対象" in capsys.readouterr().out
    assert Conversation.objects.filter(pk=session(old)).exists()

    call_command("cleanup_evaluation_sessions")
    assert "評価の会話: 1件を消しました" in capsys.readouterr().out
    assert not Conversation.objects.filter(purpose=ConversationPurpose.EVALUATION).exists()


def notification(*, days: float, read: bool = False) -> Notification:
    user = UserFactory.create()
    task = TaskDefinitionFactory.create(created_by=user)
    item = Notification.objects.create(
        user=user,
        task=task,
        event_type=NotificationEvent.SCHEDULE_FAILED,
        task_name=task.name,
        read=timezone.now() if read else None,
    )
    Notification.objects.filter(pk=item.pk).update(created=days_ago(days))
    return item


def test_notifications_are_removed_after_ninety_days(capsys):
    unread = notification(days=NOTIFICATION_DAYS + 1)
    read = notification(days=NOTIFICATION_DAYS + 1, read=True)
    recent = notification(days=NOTIFICATION_DAYS - 1)

    assert cleanup_notifications(dry_run=True) == 2
    call_command("cleanup_notifications")

    assert "画面の通知: 2件を消しました" in capsys.readouterr().out
    assert set(Notification.objects.values_list("pk", flat=True)) == {recent.pk}
    assert not Notification.objects.filter(pk__in=[unread.pk, read.pk]).exists()
