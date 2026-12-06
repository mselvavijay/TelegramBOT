from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import TaskStatus
from app.storage.models import AuditLog, Member, Task


def record_reopen_signal(session: Session, *, member_id: int) -> None:
    """Lower trust score when a member's done task is reopened."""
    member = session.get(Member, member_id)
    if member is None:
        return
    member.trust_score = max(0.0, round(member.trust_score - 0.2, 2))
    if member.trust_score < 0.6:
        member.flagged = True


def evaluate_member_trust(
    session: Session,
    *,
    member: Member,
    now: datetime,
    stale_in_progress_days: int = 5,
) -> bool:
    """Check for suspicious patterns: long in_progress without substantive updates or flip-flops.

    Returns True if member is flagged.
    """
    tasks = session.scalars(
        select(Task).where(
            Task.assignee_id == member.telegram_user_id,
            Task.status == TaskStatus.IN_PROGRESS.value,
        )
    ).all()

    for task in tasks:
        ref = task.last_substantive_update_at or task.created_at
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=now.tzinfo)
        if now - ref >= timedelta(days=stale_in_progress_days):
            task.suspicious_flag = True
            member.trust_score = max(0.0, round(member.trust_score - 0.1, 2))
            if member.trust_score < 0.6:
                member.flagged = True

    # Check rapid status flip-flopping in last 24h
    since = now - timedelta(hours=24)
    recent_changes = session.scalars(
        select(AuditLog).where(
            AuditLog.actor_id == member.telegram_user_id,
            AuditLog.action == "status_change",
            AuditLog.created_at >= since,
        )
    ).all()
    if len(recent_changes) >= 6:
        member.trust_score = max(0.0, round(member.trust_score - 0.15, 2))
        if member.trust_score < 0.6:
            member.flagged = True

    return member.flagged


def record_member_response(
    session: Session, *, member: Member, response_minutes: float
) -> None:
    """Update rolling average response time and reset ignored nudge count."""
    n = member.response_count
    member.avg_response_minutes = round(
        ((member.avg_response_minutes * n) + max(0.0, response_minutes)) / (n + 1), 1
    )
    member.response_count = n + 1
    member.ignored_nudge_count = 0
