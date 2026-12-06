from __future__ import annotations

from enum import StrEnum


class TaskStatus(StrEnum):
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    IN_REVIEW = "in_review"
    DONE = "done"
    CANCELLED = "cancelled"


class TaskPriority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"


class AckStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    NEEDS_INFO = "needs_info"


class Intent(StrEnum):
    NEW_TASK = "new_task"
    STATUS_UPDATE = "status_update"
    BLOCKER = "blocker"
    UNBLOCK = "unblock"
    DONE_CLAIM = "done_claim"
    QUESTION = "question"
    CHATTER = "chatter"


class NudgeChannel(StrEnum):
    DM = "dm"
    GROUP = "group"


class NudgeTrigger(StrEnum):
    CHECKIN = "checkin"
    DUE_SOON = "due_soon"
    OVERDUE = "overdue"
    STALE = "stale"
    ACK_TIMEOUT = "ack_timeout"
    BLOCKER_FOLLOWUP = "blocker_followup"
    REVIEW_REMINDER = "review_reminder"
