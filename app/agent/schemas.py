from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.domain.enums import Intent, TaskPriority

_INTENT_ALIASES = {
    "create_task": "new_task",
    "add_task": "new_task",
    "assign_task": "new_task",
    "update": "status_update",
    "blocked": "blocker",
    "done": "done_claim",
}


class MessageInterpretation(BaseModel):
    """Structured output from the PM Brain when interpreting a user message."""

    intent: Intent = Intent.CHATTER

    @field_validator("intent", mode="before")
    @classmethod
    def _normalize_intent(cls, v: object) -> object:
        if isinstance(v, str):
            return _INTENT_ALIASES.get(v.strip().lower(), v.strip().lower())
        return v
    task_id: int | None = None
    title: str | None = None
    assignee: str | None = None
    due_date: datetime | None = None
    due_date_unresolved: bool = False
    priority: TaskPriority = TaskPriority.NORMAL

    @field_validator("priority", mode="before")
    @classmethod
    def _normalize_priority(cls, v: object) -> object:
        if v is None:
            return TaskPriority.NORMAL
        if isinstance(v, str) and v.strip().lower() in {"low", "normal", "high"}:
            return v.strip().lower()
        return TaskPriority.NORMAL
    blocker_reason: str | None = None
    clarifying_question: str | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    reply_text: str | None = None
