"""Fast-forward simulation of multi-day PM bot behavior using FakeClock + FakeBrain."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

from app.agent.brain import FakeBrain
from app.clock import FakeClock
from app.config import Settings
from app.domain.enums import TaskPriority
from app.scheduler.jobs import run_digest_job, run_nudge_tick
from app.services import task_service
from app.storage.db import Database
from app.storage.repos import get_or_create_member, get_or_create_project_config
from app.telegram.handlers import BotDeps


class ConsoleBot:
    """Mock Telegram Bot that prints outgoing messages to stdout."""

    async def send_message(self, *, chat_id: int, text: str, **kwargs: object) -> None:
        print(f"[BOT -> {chat_id}] {text}")


async def main() -> None:
    settings = Settings(
        telegram_bot_token="sim",
        admin_user_id=100,
        allowed_chat_ids=[-1001],
        fake_llm=True,
        database_url="sqlite:///:memory:",
    )
    db = Database(settings.database_url)
    db.init()
    clock = FakeClock(datetime(2026, 1, 5, 9, 0, tzinfo=UTC))
    deps = BotDeps.create(settings=settings, db=db, clock=clock, brain=FakeBrain())
    bot = ConsoleBot()

    with db.session() as session:
        get_or_create_project_config(session, chat_id=-1001)
        sam = get_or_create_member(session, telegram_user_id=101, display_name="Sam", username="sam")
        sam.dm_enabled = True
        task_service.create_task(
            session,
            clock=clock,
            chat_id=-1001,
            title="Finish API endpoints",
            created_by=100,
            assignee_id=101,
            priority=TaskPriority.HIGH,
        )

    print("=== Day 1, 09:00: Morning check-in ===")
    await run_nudge_tick(deps, bot, is_checkin_window=True)  # type: ignore[arg-type]

    print("\n=== Day 2, 10:00: Ignored nudge escalates to Level 2 ===")
    clock.advance(days=1, hours=1)
    await run_nudge_tick(deps, bot)  # type: ignore[arg-type]

    print("\n=== Day 3, 11:00: Ignored nudge escalates to Level 3 (Group) ===")
    clock.advance(days=1, hours=1)
    await run_nudge_tick(deps, bot)  # type: ignore[arg-type]

    print("\n=== Day 3, 17:30: Daily Group Digest ===")
    clock.set(datetime(2026, 1, 7, 17, 30, tzinfo=UTC))
    await run_digest_job(deps, bot)  # type: ignore[arg-type]

    _ = SimpleNamespace  # keep import clean if extended


if __name__ == "__main__":
    asyncio.run(main())
