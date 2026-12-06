from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from app.domain.enums import Intent, TaskPriority


class MessageInterpretation(BaseModel):
    """Structured output from the PM Brain when interpreting a user message."""

    intent: Intent = Intent.CHATTER
    task_id: int | None = None
    title: str | None = None
    assignee: str | None = None
    due_date: datetime | None = None
    due_date_unresolved: bool = False
    priority: TaskPriority = TaskPriority.NORMAL
    blocker_reason: str | None = None
    clarifying_question: str | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    reply_text: str | None = None
