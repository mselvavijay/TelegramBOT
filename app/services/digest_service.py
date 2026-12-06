from __future__ import annotations

import hashlib
import html
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import TaskStatus
from app.storage.models import Member, ProjectConfig, Task


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _member_label(members: dict[int, Member], member_id: int | None) -> str:
    if member_id is None:
        return "Unowned"
    m = members.get(member_id)
    if m is None:
        return str(member_id)
    return html.escape(f"@{m.username}" if m.username else m.display_name)


def build_digest_html(
    session: Session,
    *,
    chat_id: int,
    now: datetime,
    since: datetime | None = None,
) -> tuple[str, str]:
    """Build an HTML-formatted project digest and its content hash."""
    now_utc = _ensure_utc(now)
    since_utc = _ensure_utc(since) if since else now_utc - timedelta(hours=24)

    tasks = list(
        session.scalars(select(Task).where(Task.chat_id == chat_id).order_by(Task.id.asc())).all()
    )
    members = {m.telegram_user_id: m for m in session.scalars(select(Member)).all()}

    done_recent = [
        t
        for t in tasks
        if t.status == TaskStatus.DONE.value and _ensure_utc(t.updated_at) >= since_utc
    ]
    in_progress = [t for t in tasks if t.status == TaskStatus.IN_PROGRESS.value]
    todo_tasks = [t for t in tasks if t.status == TaskStatus.TODO.value]
    in_review = [t for t in tasks if t.status == TaskStatus.IN_REVIEW.value]
    blocked = [t for t in tasks if t.status == TaskStatus.BLOCKED.value]
    overdue = [
        t
        for t in tasks
        if t.status not in {TaskStatus.DONE.value, TaskStatus.CANCELLED.value}
        and t.due_date is not None
        and _ensure_utc(t.due_date) < now_utc
    ]
    unowned = [
        t
        for t in tasks
        if t.status not in {TaskStatus.DONE.value, TaskStatus.CANCELLED.value}
        and t.assignee_id is None
    ]
    stale = [
        t
        for t in tasks
        if t.status not in {TaskStatus.DONE.value, TaskStatus.CANCELLED.value} and t.stale_flag
    ]
    suspicious = [
        t
        for t in tasks
        if t.status == TaskStatus.IN_PROGRESS.value and t.suspicious_flag
    ]

    lines: list[str] = ["<b>📋 Project Digest</b>"]

    def _fmt(t: Task) -> str:
        owner = _member_label(members, t.assignee_id)
        return f"• #{t.id} {html.escape(t.title)} ({owner})"

    def _add_section(header: str, items: list[str]) -> None:
        lines.append(f"\n<b>{header}</b>")
        if items:
            lines.extend(items)
        else:
            lines.append("• None")

    _add_section("✅ Done since last digest", [_fmt(t) for t in done_recent])
    _add_section(
        "🚧 Blocked",
        [f"{_fmt(t)} — <i>{html.escape(t.blocker_reason or 'No reason given')}</i>" for t in blocked],
    )
    _add_section("⏰ Overdue", [_fmt(t) for t in overdue])
    _add_section("👀 In Review", [_fmt(t) for t in in_review])
    _add_section("🔧 In Progress", [_fmt(t) for t in in_progress])
    _add_section("📝 To Do", [f"• #{t.id} {html.escape(t.title)}" for t in todo_tasks])
    _add_section("🙋 Unowned", [f"• #{t.id} {html.escape(t.title)}" for t in unowned])
    _add_section("🕸️ Stale / Unresponsive", [_fmt(t) for t in stale])
    if suspicious:
        _add_section(
            "ℹ️ Needs Detail Update",
            [f"{_fmt(t)} — in progress without detail updates" for t in suspicious],
        )

    body = "\n".join(lines)
    content_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return body, content_hash


def should_post_digest(session: Session, *, chat_id: int, content_hash: str) -> bool:
    """Return True if digest content changed since last_digest_hash."""
    cfg = session.get(ProjectConfig, chat_id)
    if cfg is None:
        return True
    return cfg.last_digest_hash != content_hash


def mark_digest_posted(
    session: Session, *, chat_id: int, content_hash: str, now: datetime
) -> None:
    cfg = session.get(ProjectConfig, chat_id)
    if cfg is None:
        cfg = ProjectConfig(chat_id=chat_id)
        session.add(cfg)
    cfg.last_digest_hash = content_hash
    cfg.last_digest_at = now
    session.flush()


def build_weekly_summary_html(session: Session, *, chat_id: int, now: datetime) -> str:
    """Build a concise Monday weekly summary."""
    now_utc = _ensure_utc(now)
    week_ago = now_utc - timedelta(days=7)
    tasks = list(
        session.scalars(select(Task).where(Task.chat_id == chat_id).order_by(Task.id.asc())).all()
    )
    done_week = [
        t
        for t in tasks
        if t.status == TaskStatus.DONE.value and _ensure_utc(t.updated_at) >= week_ago
    ]
    open_tasks = [
        t for t in tasks if t.status not in {TaskStatus.DONE.value, TaskStatus.CANCELLED.value}
    ]
    blocked = [t for t in open_tasks if t.status == TaskStatus.BLOCKED.value]

    lines = [
        "<b>📊 Weekly Summary</b>",
        f"• Completed this week: <b>{len(done_week)}</b>",
        f"• Currently open: <b>{len(open_tasks)}</b>",
        f"• Currently blocked: <b>{len(blocked)}</b>",
    ]
    if blocked:
        lines.append("\n<b>Active Blockers:</b>")
        for t in blocked:
            lines.append(
                f"• #{t.id} {html.escape(t.title)} — <i>{html.escape(t.blocker_reason or '')}</i>"
            )
    return "\n".join(lines)
