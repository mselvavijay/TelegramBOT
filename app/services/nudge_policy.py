from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.domain.enums import NudgeChannel, NudgeTrigger, TaskPriority, TaskStatus
from app.storage.models import Member, NudgeLog, Task

STALE_DAYS_BY_PRIORITY: dict[TaskPriority, int] = {
    TaskPriority.HIGH: 1,
    TaskPriority.NORMAL: 2,
    TaskPriority.LOW: 4,
}

ESCALATION_WAIT_HOURS: dict[int, int] = {
    1: 4,
    2: 24,
    3: 24,
}


@dataclass(frozen=True)
class NudgeDecision:
    member_id: int
    task_ids: list[int]
    channel: NudgeChannel
    trigger: NudgeTrigger
    escalation_level: int
    reason: str
    idempotency_key: str


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_hhmm(value: str) -> time:
    parts = value.strip().split(":")
    return time(hour=int(parts[0]), minute=int(parts[1]))


def is_quiet_hours(
    *,
    now: datetime,
    timezone: str,
    quiet_start: str,
    quiet_end: str,
) -> bool:
    """Return True if local time for the member falls within quiet hours."""
    local_dt = _ensure_utc(now).astimezone(ZoneInfo(timezone))
    current = local_dt.time()
    start = _parse_hhmm(quiet_start)
    end = _parse_hhmm(quiet_end)
    if start <= end:
        return start <= current < end
    return current >= start or current < end


def evaluate_member_nudge(
    *,
    member: Member,
    tasks: list[Task],
    nudge_history: list[NudgeLog],
    now: datetime,
    daily_cap: int = 3,
    recent_update_hours: int = 6,
    default_quiet_start: str = "21:00",
    default_quiet_end: str = "08:00",
    is_checkin_window: bool = False,
) -> NudgeDecision | None:
    """Pure policy function deciding whether/how/what to nudge a member."""
    now_utc = _ensure_utc(now)
    tz = member.timezone or "UTC"
    q_start = member.quiet_hours_start or default_quiet_start
    q_end = member.quiet_hours_end or default_quiet_end

    if is_quiet_hours(now=now_utc, timezone=tz, quiet_start=q_start, quiet_end=q_end):
        return None

    today_str = now_utc.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d")
    nudges_today = [
        n for n in nudge_history if _ensure_utc(n.sent_at).astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d") == today_str
    ]
    if len(nudges_today) >= daily_cap:
        return None

    # Filter eligible open tasks (skip recently updated, already stale-stopped, or done/cancelled)
    triggered: list[tuple[Task, NudgeTrigger, str]] = []
    for task in tasks:
        if task.status in {TaskStatus.DONE.value, TaskStatus.CANCELLED.value}:
            continue
        if task.stale_flag:
            continue

        last_upd = _ensure_utc(task.last_update_at or task.created_at)
        if now_utc - last_upd < timedelta(hours=recent_update_hours) and not is_checkin_window:
            continue

        prio = TaskPriority(task.priority)
        stale_days = STALE_DAYS_BY_PRIORITY[prio]
        due = _ensure_utc(task.due_date) if task.due_date else None

        if due is not None and due < now_utc:
            days_over = max(1, int((now_utc - due).total_seconds() // 86400))
            triggered.append(
                (
                    task,
                    NudgeTrigger.OVERDUE,
                    f'"{task.title}" (#{task.id}) is overdue by {days_over} day{"s" if days_over != 1 else ""}',
                )
            )
        elif due is not None and due - now_utc <= timedelta(hours=24):
            triggered.append(
                (task, NudgeTrigger.DUE_SOON, f'"{task.title}" (#{task.id}) is due within 24h')
            )
        elif now_utc - last_upd >= timedelta(days=stale_days):
            days_since = max(1, int((now_utc - last_upd).total_seconds() // 86400))
            triggered.append(
                (
                    task,
                    NudgeTrigger.STALE,
                    f'"{task.title}" (#{task.id}) has had no updates for {days_since} day{"s" if days_since != 1 else ""}',
                )
            )
        elif is_checkin_window:
            triggered.append(
                (task, NudgeTrigger.CHECKIN, f'"{task.title}" (#{task.id}) morning check-in')
            )

    if not triggered:
        return None

    # Determine escalation level from unanswered nudges
    unanswered = [n for n in nudge_history if n.responded_at is None]
    last_unanswered = max(unanswered, key=lambda n: _ensure_utc(n.sent_at), default=None)

    level = 1
    if last_unanswered is not None:
        wait_hours = ESCALATION_WAIT_HOURS.get(last_unanswered.escalation_level, 24)
        # Responsiveness adaptation: fast responders get longer intervals; chronic non-responders escalate faster
        if member.avg_response_minutes <= 15 and member.ignored_nudge_count == 0:
            wait_hours = int(wait_hours * 1.5)
        elif member.ignored_nudge_count >= 3:
            wait_hours = max(1, wait_hours // 2)

        if now_utc - _ensure_utc(last_unanswered.sent_at) < timedelta(hours=wait_hours):
            return None
        level = min(4, last_unanswered.escalation_level + 1)
    elif member.ignored_nudge_count >= 3 and not member.dm_enabled:
        level = 3

    # Choose channel
    channel = NudgeChannel.GROUP if level >= 3 or not member.dm_enabled else NudgeChannel.DM

    primary_trigger = triggered[0][1]
    task_ids = [t.id for t, _, _ in triggered]
    reason = "; ".join(r for _, _, r in triggered)
    idem_key = f"{member.telegram_user_id}:{primary_trigger.value}:{today_str}:L{level}"

    return NudgeDecision(
        member_id=member.telegram_user_id,
        task_ids=task_ids,
        channel=channel,
        trigger=primary_trigger,
        escalation_level=level,
        reason=reason,
        idempotency_key=idem_key,
    )
