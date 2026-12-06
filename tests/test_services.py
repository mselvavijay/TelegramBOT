from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.clock import FakeClock
from app.domain.enums import TaskPriority, TaskStatus
from app.services import digest_service, task_service, trust_service
from app.storage.db import Database
from app.storage.models import Task
from app.storage.repos import OptimisticLockError, get_or_create_member, save_task_with_lock


def test_digest_generation_and_no_change_skip() -> None:
    db = Database("sqlite:///:memory:")
    db.init()
    clock = FakeClock(datetime(2026, 1, 5, 17, 30, tzinfo=UTC))
    with db.session() as session:
        get_or_create_member(session, telegram_user_id=1, display_name="Sam", username="sam")
        task_service.create_task(
            session, clock=clock, chat_id=-100, title="Build <script>", created_by=1, assignee_id=1
        )
        body, h1 = digest_service.build_digest_html(session, chat_id=-100, now=clock.now())
        assert "&lt;script&gt;" in body
        assert digest_service.should_post_digest(session, chat_id=-100, content_hash=h1) is True
        digest_service.mark_digest_posted(session, chat_id=-100, content_hash=h1, now=clock.now())
        assert digest_service.should_post_digest(session, chat_id=-100, content_hash=h1) is False


def test_concurrent_update_optimistic_lock_conflict() -> None:
    db = Database("sqlite:///:memory:")
    db.init()
    clock = FakeClock()
    with db.session() as session:
        t = task_service.create_task(
            session, clock=clock, chat_id=-100, title="Lock test", created_by=1
        )
        tid = t.id

    with db.session() as s1:
        t1 = s1.get(Task, tid)
        assert t1 is not None
        save_task_with_lock(s1, t1, expected_version=1, title="Updated 1")
        with pytest.raises(OptimisticLockError):
            save_task_with_lock(s1, t1, expected_version=1, title="Stale write")


def test_duplicate_detection_and_undo() -> None:
    db = Database("sqlite:///:memory:")
    db.init()
    clock = FakeClock()
    with db.session() as session:
        t = task_service.create_task(
            session, clock=clock, chat_id=-100, title="Finish API endpoints", created_by=1
        )
        dups = task_service.find_similar_open_tasks(
            session, chat_id=-100, title="Finish API endpoint"
        )
        assert len(dups) == 1
        assert dups[0].id == t.id

        msg = task_service.undo_last_action(session, clock=clock, actor_id=1)
        assert msg is not None and "cancelled" in msg
        assert t.status == TaskStatus.CANCELLED.value


def test_trust_signals_flag_member_on_reopens_and_stale_in_progress() -> None:
    db = Database("sqlite:///:memory:")
    db.init()
    clock = FakeClock()
    with db.session() as session:
        m = get_or_create_member(session, telegram_user_id=7, display_name="Alex")
        trust_service.record_reopen_signal(session, member_id=7)
        trust_service.record_reopen_signal(session, member_id=7)
        trust_service.record_reopen_signal(session, member_id=7)
        assert m.flagged is True
        assert m.trust_score < 0.6

        t = task_service.create_task(
            session,
            clock=clock,
            chat_id=-100,
            title="Low prio task",
            created_by=1,
            assignee_id=7,
            priority=TaskPriority.LOW,
        )
        # Because member is flagged, even low-priority done claim goes to in_review
        updated = task_service.handle_done_claim(session, clock=clock, task=t, claimant_id=7)
        assert updated.status == TaskStatus.IN_REVIEW.value
