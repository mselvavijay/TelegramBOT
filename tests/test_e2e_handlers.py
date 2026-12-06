from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram import Chat, Message, Update, User
from telegram.constants import ChatType

from app.agent.brain import FakeBrain
from app.clock import FakeClock
from app.config import Settings
from app.scheduler.jobs import run_nudge_tick
from app.storage.db import Database
from app.storage.models import Task
from app.telegram.handlers import BotDeps, cmd_done, cmd_start, cmd_status, handle_message


def _make_context(deps: BotDeps) -> SimpleNamespace:
    bot = SimpleNamespace(id=9999, username="pm_test_bot", send_message=AsyncMock())
    app = SimpleNamespace(bot_data={"deps": deps}, bot=bot)
    return SimpleNamespace(application=app, bot=bot, args=[])


def _make_update(
    *,
    update_id: int,
    text: str,
    chat_id: int = -1001,
    chat_type: str = ChatType.GROUP,
    user_id: int = 101,
    username: str = "sam",
) -> Update:
    user = User(id=user_id, first_name="Sam", is_bot=False, username=username)
    chat = Chat(id=chat_id, type=chat_type)
    msg = Message(
        message_id=update_id,
        date=datetime(2026, 1, 5, 9, 0, tzinfo=UTC),
        chat=chat,
        from_user=user,
        text=text,
    )
    # Attach a mock bot so reply_text works
    msg.set_bot(SimpleNamespace(send_message=AsyncMock()))
    return Update(update_id=update_id, message=msg)


@pytest.mark.asyncio
async def test_e2e_telegram_flow_and_scheduler_idempotency() -> None:
    settings = Settings(
        telegram_bot_token="fake",
        admin_user_id=101,
        allowed_chat_ids=[-1001],
        fake_llm=True,
        database_url="sqlite:///:memory:",
    )
    db = Database(settings.database_url)
    db.init()
    clock = FakeClock(datetime(2026, 1, 5, 9, 0, tzinfo=UTC))
    deps = BotDeps.create(settings=settings, db=db, clock=clock, brain=FakeBrain())
    ctx = _make_context(deps)

    # 1. /start in DM enables DMs
    u_start = _make_update(update_id=1, text="/start", chat_id=101, chat_type=ChatType.PRIVATE)
    await cmd_start(u_start, ctx)

    # 2. Natural-language task creation in group
    u_task = _make_update(update_id=2, text="@pm_test_bot Sam to finish the API by Friday")
    await handle_message(u_task, ctx)

    with db.session() as session:
        task = session.get(Task, 1)
        assert task is not None
        assert task.title == "finish the API"
        assert task.assignee_id == 101

    # 3. Duplicate update_id is ignored
    await handle_message(u_task, ctx)
    with db.session() as session:
        assert session.query(Task).count() == 1

    # 4. Scheduler check-in sends once, and second tick is idempotent
    sent1 = await run_nudge_tick(deps, ctx.bot, is_checkin_window=True)
    sent2 = await run_nudge_tick(deps, ctx.bot, is_checkin_window=True)
    assert sent1 == 1
    assert sent2 == 0

    # 5. /done moves task to in_review (normal priority)
    ctx.args = ["1"]
    u_done = _make_update(update_id=3, text="/done 1")
    await cmd_done(u_done, ctx)
    with db.session() as session:
        task = session.get(Task, 1)
        assert task is not None
        assert task.status == "in_review"

    # 6. /status posts digest
    ctx.args = []
    u_status = _make_update(update_id=4, text="/status")
    await cmd_status(u_status, ctx)
