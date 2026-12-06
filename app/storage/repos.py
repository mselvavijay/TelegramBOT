from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.storage.models import (
    AuditLog,
    Member,
    NudgeLog,
    PendingClarification,
    ProcessedUpdate,
    ProjectConfig,
    Task,
    Update,
)


class OptimisticLockError(RuntimeError):
    """Raised when a task update conflicts with a concurrent modification."""


def get_or_create_member(
    session: Session,
    *,
    telegram_user_id: int,
    display_name: str,
    username: str | None = None,
    timezone: str = "UTC",
) -> Member:
    member = session.get(Member, telegram_user_id)
    if member is None:
        member = Member(
            telegram_user_id=telegram_user_id,
            username=username.lower() if username else None,
            display_name=display_name,
            timezone=timezone,
        )
        session.add(member)
        session.flush()
    else:
        if username and member.username != username.lower():
            member.username = username.lower()
        if display_name and member.display_name != display_name:
            member.display_name = display_name
    return member


def find_member_by_handle_or_name(session: Session, query: str) -> list[Member]:
    cleaned = query.strip().lstrip("@").lower()
    if not cleaned:
        return []
    members = session.scalars(select(Member)).all()
    exact = [
        m
        for m in members
        if (m.username and m.username.lower() == cleaned)
        or m.display_name.lower() == cleaned
    ]
    if exact:
        return exact
    return [
        m
        for m in members
        if (m.username and cleaned in m.username.lower())
        or cleaned in m.display_name.lower()
    ]


def save_task_with_lock(session: Session, task: Task, expected_version: int, **changes: object) -> Task:
    """Update task fields atomically using optimistic locking on version."""
    stmt = (
        update(Task)
        .where(Task.id == task.id, Task.version == expected_version)
        .values(version=expected_version + 1, **changes)
    )
    result = session.execute(stmt)
    if result.rowcount == 0:
        raise OptimisticLockError(f"Task #{task.id} was modified concurrently. Please retry.")
    session.refresh(task)
    return task


def record_audit(
    session: Session,
    *,
    task_id: int | None,
    actor_id: int,
    action: str,
    from_value: str | None,
    to_value: str | None,
    source: str,
    confidence: float = 1.0,
    created_at: datetime | None = None,
) -> AuditLog:
    entry = AuditLog(
        task_id=task_id,
        actor_id=actor_id,
        action=action,
        from_value=from_value,
        to_value=to_value,
        source=source,
        confidence=confidence,
    )
    if created_at is not None:
        entry.created_at = created_at
    session.add(entry)
    session.flush()
    return entry


def is_update_processed(session: Session, update_id: int) -> bool:
    return session.get(ProcessedUpdate, update_id) is not None


def mark_update_processed(session: Session, update_id: int, processed_at: datetime) -> None:
    if session.get(ProcessedUpdate, update_id) is None:
        session.add(ProcessedUpdate(update_id=update_id, processed_at=processed_at))


def get_or_create_project_config(
    session: Session,
    *,
    chat_id: int,
    checkin_time: str = "09:00",
    digest_time: str = "17:30",
    timezone: str = "UTC",
) -> ProjectConfig:
    cfg = session.get(ProjectConfig, chat_id)
    if cfg is None:
        cfg = ProjectConfig(
            chat_id=chat_id,
            checkin_time=checkin_time,
            digest_time=digest_time,
            timezone=timezone,
        )
        session.add(cfg)
        session.flush()
    return cfg


def list_open_tasks(session: Session, chat_id: int | None = None) -> list[Task]:
    stmt = select(Task).where(Task.status.notin_(["done", "cancelled"]))
    if chat_id is not None:
        stmt = stmt.where(Task.chat_id == chat_id)
    return list(session.scalars(stmt.order_by(Task.id.asc())).all())


def list_member_open_tasks(session: Session, member_id: int) -> list[Task]:
    stmt = (
        select(Task)
        .where(Task.assignee_id == member_id, Task.status.notin_(["done", "cancelled"]))
        .order_by(Task.id.asc())
    )
    return list(session.scalars(stmt).all())


def add_task_update(
    session: Session,
    *,
    task_id: int,
    member_id: int,
    text: str,
    parsed_status: str | None,
    confidence: float,
    substantive: bool,
    verified: bool = False,
    created_at: datetime | None = None,
) -> Update:
    upd = Update(
        task_id=task_id,
        member_id=member_id,
        text=text,
        parsed_status=parsed_status,
        confidence=confidence,
        substantive=substantive,
        verified=verified,
    )
    if created_at is not None:
        upd.created_at = created_at
    session.add(upd)
    session.flush()
    return upd


def get_nudge_by_idempotency_key(session: Session, key: str) -> NudgeLog | None:
    return session.scalar(select(NudgeLog).where(NudgeLog.idempotency_key == key))


def list_active_clarifications(
    session: Session, *, chat_id: int, user_id: int, now: datetime
) -> list[PendingClarification]:
    stmt = (
        select(PendingClarification)
        .where(
            PendingClarification.chat_id == chat_id,
            PendingClarification.user_id == user_id,
            PendingClarification.resolved.is_(False),
            PendingClarification.expires_at > now,
        )
        .order_by(PendingClarification.id.desc())
    )
    return list(session.scalars(stmt).all())
