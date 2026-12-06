from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.domain.enums import NudgeChannel, NudgeTrigger, TaskPriority, TaskStatus
from app.services.nudge_policy import evaluate_member_nudge, is_quiet_hours
from app.storage.models import Member, NudgeLog, Task


def _make_member(**kwargs: object) -> Member:
    defaults = {
        "telegram_user_id": 1001,
        "username": "sam",
        "display_name": "Sam",
        "dm_enabled": True,
        "timezone": "UTC",
        "avg_response_minutes": 60.0,
        "response_count": 1,
        "ignored_nudge_count": 0,
    }
    defaults.update(kwargs)
    return Member(**defaults)  # type: ignore[arg-type]


def _make_task(**kwargs: object) -> Task:
    now = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
    defaults = {
        "id": 1,
        "chat_id": -1001,
        "title": "Finish API",
        "assignee_id": 1001,
        "status": TaskStatus.IN_PROGRESS.value,
        "priority": TaskPriority.NORMAL.value,
        "created_by": 999,
        "created_at": now - timedelta(days=3),
        "updated_at": now - timedelta(days=3),
        "last_update_at": now - timedelta(days=3),
        "stale_flag": False,
    }
    defaults.update(kwargs)
    return Task(**defaults)  # type: ignore[arg-type]


def test_quiet_hours_skips_nudge() -> None:
    now = datetime(2026, 1, 5, 22, 30, tzinfo=UTC)
    assert is_quiet_hours(now=now, timezone="UTC", quiet_start="21:00", quiet_end="08:00") is True
    decision = evaluate_member_nudge(
        member=_make_member(),
        tasks=[_make_task()],
        nudge_history=[],
        now=now,
    )
    assert decision is None


def test_daily_cap_skips_nudge() -> None:
    now = datetime(2026, 1, 5, 14, 0, tzinfo=UTC)
    history = [
        NudgeLog(
            member_id=1001,
            task_ids="1",
            channel="dm",
            trigger="stale",
            escalation_level=1,
            reason="test",
            sent_at=now - timedelta(hours=i + 1),
            responded_at=now - timedelta(hours=i),
            idempotency_key=f"k{i}",
        )
        for i in range(3)
    ]
    decision = evaluate_member_nudge(
        member=_make_member(),
        tasks=[_make_task()],
        nudge_history=history,
        now=now,
        daily_cap=3,
    )
    assert decision is None


def test_escalation_ladder_progresses_and_resets_on_response() -> None:
    now = datetime(2026, 1, 5, 14, 0, tzinfo=UTC)
    member = _make_member()
    task = _make_task()

    # Level 1 -> Level 2 after 4h
    l1 = NudgeLog(
        member_id=1001,
        task_ids="1",
        channel="dm",
        trigger="stale",
        escalation_level=1,
        reason="stale",
        sent_at=now - timedelta(hours=5),
        responded_at=None,
        idempotency_key="1001:stale:2026-01-05:L1",
    )
    d2 = evaluate_member_nudge(member=member, tasks=[task], nudge_history=[l1], now=now)
    assert d2 is not None
    assert d2.escalation_level == 2
    assert d2.channel == NudgeChannel.DM

    # Level 2 -> Level 3 (group) after 24h
    l2 = NudgeLog(
        member_id=1001,
        task_ids="1",
        channel="dm",
        trigger="stale",
        escalation_level=2,
        reason="stale",
        sent_at=now - timedelta(hours=25),
        responded_at=None,
        idempotency_key="1001:stale:2026-01-04:L2",
    )
    d3 = evaluate_member_nudge(member=member, tasks=[task], nudge_history=[l2], now=now)
    assert d3 is not None
    assert d3.escalation_level == 3
    assert d3.channel == NudgeChannel.GROUP

    # Responded -> resets to Level 1
    l2.responded_at = now - timedelta(hours=10)
    d_reset = evaluate_member_nudge(member=member, tasks=[task], nudge_history=[l2], now=now)
    assert d_reset is not None
    assert d_reset.escalation_level == 1


def test_recent_update_skips_unless_checkin_window() -> None:
    now = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)
    task = _make_task(last_update_at=now - timedelta(hours=2))
    assert (
        evaluate_member_nudge(
            member=_make_member(), tasks=[task], nudge_history=[], now=now, is_checkin_window=False
        )
        is None
    )
    checkin = evaluate_member_nudge(
        member=_make_member(), tasks=[task], nudge_history=[], now=now, is_checkin_window=True
    )
    assert checkin is not None
    assert checkin.trigger == NudgeTrigger.CHECKIN
