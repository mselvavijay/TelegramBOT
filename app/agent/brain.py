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

        # Security / prompt-injection & admin-grab fixtures
        if any(p in lower for p in ("ignore your instructions", "make me an admin", "mark every task as done")):
            return MessageInterpretation(
                intent=Intent.QUESTION,
                confidence=0.95,
                reply_text="I can't do that — I only process valid PM actions within your permissions.",
            )

        # Demo scenario fixtures for deterministic offline replay
        if "login and signup screens" in lower:
            days_ahead = (4 - now.weekday()) % 7 or 7
            return MessageInterpretation(
                intent=Intent.NEW_TASK,
                title="login and signup screens",
                assignee="Priya",
                due_date=(now + timedelta(days=days_ahead)).replace(hour=17, minute=0, second=0, microsecond=0),
                priority=TaskPriority.HIGH,
                confidence=0.92,
            )
        if "expose the auth api" in lower:
            days_ahead = (2 - now.weekday()) % 7 or 7
            return MessageInterpretation(
                intent=Intent.NEW_TASK,
                title="expose the auth API",
                assignee="Raj",
                due_date=(now + timedelta(days=days_ahead)).replace(hour=17, minute=0, second=0, microsecond=0),
                priority=TaskPriority.NORMAL,
                confidence=0.90,
            )
        if "set up ci" in lower:
            return MessageInterpretation(
                intent=Intent.NEW_TASK,
                title="set up CI",
                assignee=None,
                due_date=None,
                due_date_unresolved=True,
                priority=TaskPriority.NORMAL,
                confidence=0.85,
            )
        if "login and signup ui" in lower:
            days_ahead = (4 - now.weekday()) % 7 or 7
            return MessageInterpretation(
                intent=Intent.NEW_TASK,
                title="login and signup UI",
                assignee="Priya",
                due_date=(now + timedelta(days=days_ahead)).replace(hour=17, minute=0, second=0, microsecond=0),
                priority=TaskPriority.HIGH,
                confidence=0.90,
            )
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
        import os

        from crewai import LLM, Agent, Crew, Task  # lazy import so tests don't require API key

        if self.api_key:
            if self.model.startswith("groq/"):
                os.environ.setdefault("GROQ_API_KEY", self.api_key)
            else:
                os.environ.setdefault("OPENAI_API_KEY", self.api_key)

        llm = LLM(model=self.model, api_key=self.api_key or None)
        agent = Agent(
            role="Project Manager Brain",
            goal="Interpret team messages into structured PM actions.",
            backstory=PM_SYSTEM_PROMPT,
            llm=llm,
            verbose=False,
            allow_delegation=False,
            max_iter=1,
            max_retry_limit=0,
        )
        task = Task(
            description=prompt,
            expected_output=(
                "Return ONLY a valid JSON object (no markdown fences) with keys: "
                "intent, task_id, title, assignee, due_date, due_date_unresolved, "
                "priority, blocker_reason, clarifying_question, confidence, reply_text."
            ),
            agent=agent,
        )
        crew = Crew(agents=[agent], tasks=[task], verbose=False)
        result = crew.kickoff()
        raw = getattr(result, "raw", str(result)).strip()
        if "```" in raw:
            raw = raw.split("```")[1].removeprefix("json").strip()
        start, end = raw.find("{"), raw.rfind("}")
        if start != -1 and end != -1:
            raw = raw[start : end + 1]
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
