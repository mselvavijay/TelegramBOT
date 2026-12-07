from __future__ import annotations

from datetime import datetime, timedelta
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clock import Clock
from app.domain.enums import AckStatus, TaskPriority, TaskStatus
from app.domain.state_machine import resolve_done_claim_target, validate_transition
from app.storage.models import AuditLog, Member, PendingClarification, Task
from app.storage.repos import (
    add_task_update,
    list_open_tasks,
    record_audit,
    save_task_with_lock,
)

NON_SUBSTANTIVE_PHRASES = frozenset(
    {
        "on it",
        "still working",
        "still working on it",
        "working on it",
        "yep",
        "yes",
        "ok",
        "okay",
        "wip",
        "in progress",
        "almost",
        "soon",
    }
)


def is_substantive_update(text: str) -> bool:
    """Return True if update text adds real content (progress, ETA, link, blocker)."""
    cleaned = text.strip().lower().rstrip(".!")
    if not cleaned or cleaned in NON_SUBSTANTIVE_PHRASES:
        return False
    return not (len(cleaned.split()) <= 2 and "http" not in cleaned and "#" not in cleaned)


def find_similar_open_tasks(
    session: Session, *, chat_id: int, title: str, threshold: float = 0.72
) -> list[Task]:
    """Find open tasks in the same chat with similar titles."""
    open_tasks = list_open_tasks(session, chat_id=chat_id)
    target = title.strip().lower()
    matches: list[Task] = []
    for task in open_tasks:
        ratio = SequenceMatcher(None, target, task.title.strip().lower()).ratio()
        if ratio >= threshold or (len(target) >= 6 and target in task.title.lower()):
            matches.append(task)
    return matches


def create_task(
    session: Session,
    *,
    clock: Clock,
    chat_id: int,
    title: str,
    created_by: int,
    assignee_id: int | None = None,
    description: str | None = None,
    priority: TaskPriority = TaskPriority.NORMAL,
    due_date: datetime | None = None,
    source_message_id: int | None = None,
    source: str = "user",
    confidence: float = 1.0,
) -> Task:
    now = clock.now()
    task = Task(
        chat_id=chat_id,
        title=title.strip(),
        description=description,
        assignee_id=assignee_id,
        status=TaskStatus.TODO.value,
        priority=priority.value,
        due_date=due_date,
        created_by=created_by,
        created_at=now,
        updated_at=now,
        ack_status=AckStatus.PENDING.value,
        source_message_id=source_message_id,
    )
    session.add(task)
    session.flush()
    record_audit(
        session,
        task_id=task.id,
        actor_id=created_by,
        action="create_task",
        from_value=None,
        to_value=task.title,
        source=source,
        confidence=confidence,
        created_at=now,
    )
    return task


def assign_task(
    session: Session,
    *,
    clock: Clock,
    task: Task,
    assignee_id: int | None,
    actor_id: int,
    source: str = "user",
    confidence: float = 1.0,
) -> Task:
    now = clock.now()
    old_assignee = str(task.assignee_id) if task.assignee_id is not None else None
    new_assignee = str(assignee_id) if assignee_id is not None else None
    updated = save_task_with_lock(
        session,
        task,
        task.version,
        assignee_id=assignee_id,
        ack_status=AckStatus.PENDING.value,
        updated_at=now,
    )
    record_audit(
        session,
        task_id=task.id,
        actor_id=actor_id,
        action="assign_task",
        from_value=old_assignee,
        to_value=new_assignee,
        source=source,
        confidence=confidence,
        created_at=now,
    )
    return updated


def ack_task(
    session: Session,
    *,
    clock: Clock,
    task: Task,
    actor_id: int,
    ack: AckStatus,
) -> Task:
    """Handle Accept / Can't take it / Need info callback."""
    now = clock.now()
    if task.ack_status == ack.value:
        return task

    changes: dict[str, object] = {"ack_status": ack.value, "updated_at": now}
    if ack == AckStatus.ACCEPTED and task.status == TaskStatus.TODO.value:
        validate_transition(TaskStatus.TODO, TaskStatus.IN_PROGRESS)
        changes["status"] = TaskStatus.IN_PROGRESS.value
        changes["last_update_at"] = now
    elif ack == AckStatus.DECLINED:
        changes["assignee_id"] = None

    updated = save_task_with_lock(session, task, task.version, **changes)
    record_audit(
        session,
        task_id=task.id,
        actor_id=actor_id,
        action=f"ack_{ack.value}",
        from_value=task.ack_status,
        to_value=ack.value,
        source="callback",
        created_at=now,
    )
    return updated


def transition_task_status(
    session: Session,
    *,
    clock: Clock,
    task: Task,
    target: TaskStatus,
    actor_id: int,
    source: str = "user",
    confidence: float = 1.0,
    blocker_reason: str | None = None,
    proof_text: str | None = None,
) -> Task:
    current = TaskStatus(task.status)
    if current == target:
        return task
    validate_transition(current, target)
    now = clock.now()
    changes: dict[str, object] = {
        "status": target.value,
        "updated_at": now,
        "last_update_at": now,
        "stale_flag": False,
    }
    if target == TaskStatus.BLOCKED and blocker_reason is not None:
        changes["blocker_reason"] = blocker_reason
    if target == TaskStatus.IN_PROGRESS and current == TaskStatus.BLOCKED:
        changes["blocker_reason"] = None
        changes["blocker_owner"] = None
        changes["expected_resolution_at"] = None
    if proof_text is not None:
        changes["proof_text"] = proof_text

    updated = save_task_with_lock(session, task, task.version, **changes)
    record_audit(
        session,
        task_id=task.id,
        actor_id=actor_id,
        action="status_change",
        from_value=current.value,
        to_value=target.value,
        source=source,
        confidence=confidence,
        created_at=now,
    )
    return updated


def handle_done_claim(
    session: Session,
    *,
    clock: Clock,
    task: Task,
    claimant_id: int,
    proof_text: str | None = None,
    source: str = "user",
    confidence: float = 1.0,
) -> Task:
    """Apply Section 6.1 done-claim rule: in_review unless low+owner+unflagged."""
    current = TaskStatus(task.status)
    if current in (TaskStatus.TODO, TaskStatus.BLOCKED):
        task = transition_task_status(
            session,
            clock=clock,
            task=task,
            target=TaskStatus.IN_PROGRESS,
            actor_id=claimant_id,
            source=source,
            confidence=confidence,
        )
    member = session.get(Member, claimant_id)
    member_flagged = member.flagged if member else False
    target = resolve_done_claim_target(
        priority=TaskPriority(task.priority),
        claimant_id=claimant_id,
        assignee_id=task.assignee_id,
        member_flagged=member_flagged,
    )
    return transition_task_status(
        session,
        clock=clock,
        task=task,
        target=target,
        actor_id=claimant_id,
        source=source,
        confidence=confidence,
        proof_text=proof_text,
    )


def record_progress_update(
    session: Session,
    *,
    clock: Clock,
    task: Task,
    member_id: int,
    text: str,
    confidence: float = 1.0,
    parsed_status: str | None = None,
) -> tuple[Task, bool]:
    """Record an update; auto-move todo -> in_progress on first substantive update."""
    now = clock.now()
    substantive = is_substantive_update(text)
    add_task_update(
        session,
        task_id=task.id,
        member_id=member_id,
        text=text,
        parsed_status=parsed_status,
        confidence=confidence,
        substantive=substantive,
        created_at=now,
    )
    changes: dict[str, object] = {
        "last_update_at": now,
        "updated_at": now,
        "stale_flag": False,
    }
    if substantive:
        changes["last_substantive_update_at"] = now
        if task.status == TaskStatus.TODO.value:
            validate_transition(TaskStatus.TODO, TaskStatus.IN_PROGRESS)
            changes["status"] = TaskStatus.IN_PROGRESS.value
            record_audit(
                session,
                task_id=task.id,
                actor_id=member_id,
                action="status_change",
                from_value=TaskStatus.TODO.value,
                to_value=TaskStatus.IN_PROGRESS.value,
                source="substantive_update",
                confidence=confidence,
                created_at=now,
            )
    updated = save_task_with_lock(session, task, task.version, **changes)
    return updated, substantive


def create_pending_clarification(
    session: Session,
    *,
    clock: Clock,
    chat_id: int,
    user_id: int,
    kind: str,
    payload_json: str,
    expiry_hours: int = 24,
    message_id: int | None = None,
) -> PendingClarification:
    now = clock.now()
    item = PendingClarification(
        chat_id=chat_id,
        user_id=user_id,
        message_id=message_id,
        kind=kind,
        payload_json=payload_json,
        expires_at=now + timedelta(hours=expiry_hours),
        created_at=now,
    )
    session.add(item)
    session.flush()
    return item


def undo_last_action(session: Session, *, clock: Clock, actor_id: int) -> str | None:
    """Revert the most recent non-reverted AuditLog action for a task."""
    stmt = (
        select(AuditLog)
        .where(AuditLog.reverted.is_(False), AuditLog.task_id.is_not(None))
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    entry = session.scalar(stmt)
    if entry is None or entry.task_id is None:
        return None
    task = session.get(Task, entry.task_id)
    if task is None:
        return None

    now = clock.now()
    if entry.action == "create_task":
        if task.status != TaskStatus.CANCELLED.value:
            save_task_with_lock(
                session,
                task,
                task.version,
                status=TaskStatus.CANCELLED.value,
                updated_at=now,
            )
        msg = f"Undid creation of #{task.id} ({task.title}) -> cancelled."
    elif entry.action == "status_change" and entry.from_value:
        save_task_with_lock(
            session,
            task,
            task.version,
            status=entry.from_value,
            updated_at=now,
        )
        msg = f"Undid status change on #{task.id} -> back to {entry.from_value}."
    elif entry.action == "assign_task":
        prev_assignee = int(entry.from_value) if entry.from_value else None
        save_task_with_lock(
            session,
            task,
            task.version,
            assignee_id=prev_assignee,
            updated_at=now,
        )
        msg = f"Undid assignment on #{task.id}."
    else:
        return None

    entry.reverted = True
    record_audit(
        session,
        task_id=task.id,
        actor_id=actor_id,
        action=f"undo_{entry.action}",
        from_value=entry.to_value,
        to_value=entry.from_value,
        source="undo",
        created_at=now,
    )
    return msg
