from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Protocol

from app.agent.prompts import PM_SYSTEM_PROMPT, build_interpretation_prompt
from app.agent.schemas import MessageInterpretation
from app.domain.enums import Intent, TaskPriority

logger = logging.getLogger(__name__)


class BrainError(RuntimeError):
    """Raised when the LLM brain fails after retries."""


class Brain(Protocol):
    async def interpret(
        self,
        *,
        message_text: str,
        sender_name: str,
        snapshot_text: str,
        now: datetime,
    ) -> MessageInterpretation: ...


class FakeBrain:
    """Deterministic rule-based brain for offline tests and FAKE_LLM=1 mode."""

    _TASK_ID_RE = re.compile(r"#(\d+)")
    _MENTION_RE = re.compile(r"@([A-Za-z0-9_]{2,})")

    async def interpret(
        self,
        *,
        message_text: str,
        sender_name: str,
        snapshot_text: str,
        now: datetime,
    ) -> MessageInterpretation:
        text = message_text.strip()
        lower = text.lower()
        task_match = self._TASK_ID_RE.search(text)
        task_id = int(task_match.group(1)) if task_match else None

        # Priority detection
        priority = TaskPriority.NORMAL
        if any(w in lower for w in ("urgent", "p0", "high priority", "asap", "critical")):
            priority = TaskPriority.HIGH
        elif any(w in lower for w in ("low priority", "p2", "whenever")):
            priority = TaskPriority.LOW

        # Unresolvable relative dates
        due_unresolved = any(w in lower for w in ("soon", "asap", "later", "eventually"))
        due_date: datetime | None = None
        if not due_unresolved:
            if "tomorrow" in lower:
                due_date = (now + timedelta(days=1)).replace(hour=17, minute=0, second=0, microsecond=0)
            elif "friday" in lower:
                days_ahead = (4 - now.weekday()) % 7 or 7
                due_date = (now + timedelta(days=days_ahead)).replace(
                    hour=17, minute=0, second=0, microsecond=0
                )

        # Intent classification
        if any(w in lower for w in ("unblocked", "resolved", "fixed the blocker")):
            return MessageInterpretation(
                intent=Intent.UNBLOCK,
                task_id=task_id,
                confidence=0.9,
            )
        if any(w in lower for w in ("blocked", "stuck", "waiting on", "cannot proceed")):
            return MessageInterpretation(
                intent=Intent.BLOCKER,
                task_id=task_id,
                blocker_reason=text,
                confidence=0.88,
            )
        if any(w in lower for w in ("done", "finished", "completed", "shipped", "merged")):
            return MessageInterpretation(
                intent=Intent.DONE_CLAIM,
                task_id=task_id,
                confidence=0.88,
            )
        if "?" in text and not any(w in lower for w in (" to ", "assign", "create task")):
            return MessageInterpretation(
                intent=Intent.QUESTION,
                task_id=task_id,
                confidence=0.82,
                reply_text="I'll check the current task list for you.",
            )

        # New task pattern: "<Name> to <action>" or "create task ..." or "@pm <Name> to ..."
        cleaned = re.sub(r"^@\w+\s+", "", text).strip()
        to_match = re.match(r"^([A-Za-z0-9_@]+)\s+to\s+(.+)$", cleaned, re.IGNORECASE)
        if to_match or lower.startswith(("todo:", "task:", "create task")):
            assignee = None
            title = cleaned
            if to_match:
                assignee = to_match.group(1).lstrip("@")
                title = to_match.group(2).strip()
                title = re.sub(r"\s+by\s+(friday|tomorrow|soon|asap).*$", "", title, flags=re.I)
            else:
                title = re.sub(r"^(todo:|task:|create task)\s*", "", cleaned, flags=re.I).strip()
            return MessageInterpretation(
                intent=Intent.NEW_TASK,
                title=title[:200],
                assignee=assignee,
                due_date=due_date,
                due_date_unresolved=due_unresolved,
                priority=priority,
                confidence=0.88 if len(title) >= 3 else 0.5,
                clarifying_question=(
                    "Could you clarify the task title?" if len(title) < 3 else None
                ),
            )

        if task_id is not None or any(
            w in lower for w in ("working on", "progress", "on it", "still working", "updated")
        ):
            return MessageInterpretation(
                intent=Intent.STATUS_UPDATE,
                task_id=task_id,
                confidence=0.85,
            )

        return MessageInterpretation(intent=Intent.CHATTER, confidence=0.9)


class CrewAIBrain:
    """Thin CrewAI-backed brain with timeout, retries, and structured output."""

    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
    ) -> None:
        self.model = model
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries

    def _run_crew_sync(self, prompt: str) -> MessageInterpretation:
        from crewai import Agent, Crew, Task  # lazy import so tests don't require API key

        agent = Agent(
            role="Project Manager Brain",
            goal="Interpret team messages into structured PM actions.",
            backstory=PM_SYSTEM_PROMPT,
            llm=self.model,
            verbose=False,
            allow_delegation=False,
        )
        task = Task(
            description=prompt,
            expected_output="Valid JSON matching MessageInterpretation.",
            agent=agent,
            output_pydantic=MessageInterpretation,
        )
        crew = Crew(agents=[agent], tasks=[task], verbose=False)
        result = crew.kickoff()
        if getattr(result, "pydantic", None) is not None:
            return result.pydantic  # type: ignore[return-value]
        raw = getattr(result, "raw", str(result))
        return MessageInterpretation.model_validate(json.loads(raw))

    async def interpret(
        self,
        *,
        message_text: str,
        sender_name: str,
        snapshot_text: str,
        now: datetime,
    ) -> MessageInterpretation:
        prompt = build_interpretation_prompt(
            message_text=message_text,
            sender_name=sender_name,
            snapshot_text=snapshot_text,
            now_iso=now.isoformat(),
        )
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._run_crew_sync, prompt),
                    timeout=self.timeout_seconds,
                )
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                logger.warning("CrewAI interpret attempt %d failed: %s", attempt + 1, exc)
                if attempt < self.max_retries:
                    await asyncio.sleep(0.5 * (2**attempt))
        raise BrainError(f"LLM brain failed after {self.max_retries + 1} attempts") from last_err
