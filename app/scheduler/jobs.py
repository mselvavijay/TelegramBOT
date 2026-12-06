from __future__ import annotations

import html
import logging
from datetime import time

from sqlalchemy import select
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import Forbidden
from telegram.ext import Application, ContextTypes

from app.domain.enums import NudgeChannel
from app.services import digest_service, nudge_policy, trust_service
from app.storage.models import Member, NudgeLog, ProjectConfig, Task
from app.storage.repos import get_nudge_by_idempotency_key, list_member_open_tasks
from app.telegram.handlers import BotDeps

logger = logging.getLogger(__name__)


def _checkin_keyboard(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("On track", callback_data=f"checkin:{task_id}:ontrack"),
                InlineKeyboardButton("Blocked", callback_data=f"checkin:{task_id}:blocked"),
                InlineKeyboardButton("Done", callback_data=f"checkin:{task_id}:done"),
            ]
        ]
    )


async def run_nudge_tick(
    deps: BotDeps,
    bot: Bot,
    *,
    is_checkin_window: bool = False,
) -> int:
    """Evaluate nudge_policy for all members and send batched nudges. Returns count sent."""
    now = deps.clock.now()
    sent_count = 0

    with deps.db.session() as session:
        members = list(session.scalars(select(Member)).all())

    for member in members:
        with deps.db.session() as session:
            m = session.get(Member, member.telegram_user_id)
            if m is None:
                continue
            trust_service.evaluate_member_trust(session, member=m, now=now)
            tasks = list_member_open_tasks(session, m.telegram_user_id)
            if not tasks:
                continue
            history = list(
                session.scalars(
                    select(NudgeLog).where(NudgeLog.member_id == m.telegram_user_id)
                ).all()
            )
            decision = nudge_policy.evaluate_member_nudge(
                member=m,
                tasks=tasks,
                nudge_history=history,
                now=now,
                daily_cap=deps.settings.daily_proactive_cap,
                recent_update_hours=deps.settings.recent_update_hours,
                default_quiet_start=deps.settings.quiet_hours_start,
                default_quiet_end=deps.settings.quiet_hours_end,
                is_checkin_window=is_checkin_window,
            )
            if decision is None:
                continue
            if get_nudge_by_idempotency_key(session, decision.idempotency_key) is not None:
                continue

            target_chat_id = (
                m.telegram_user_id
                if decision.channel == NudgeChannel.DM
                else tasks[0].chat_id
            )
            mention = f"@{m.username}" if m.username else m.display_name
            if decision.escalation_level >= 4:
                for tid in decision.task_ids:
                    t = session.get(Task, tid)
                    if t is not None:
                        t.stale_flag = True
                msg_text = (
                    f"⚠️ Escalation to creator: {mention} has not responded on "
                    f"{decision.reason}. Marked stale/unresponsive; stopping further nudges."
                )
            elif decision.escalation_level == 2:
                msg_text = f"Hey {mention}, quick follow-up: {decision.reason}. Any update?"
            elif decision.escalation_level == 3:
                msg_text = f"{mention} — checking in here: {decision.reason}."
            else:
                msg_text = f"Hi {mention}, {decision.reason}."

            kb = _checkin_keyboard(decision.task_ids[0]) if len(decision.task_ids) == 1 else None
            try:
                await bot.send_message(chat_id=target_chat_id, text=msg_text, reply_markup=kb)
            except Forbidden:
                m.dm_enabled = False
                if not m.dm_invite_sent and tasks:
                    m.dm_invite_sent = True
                    await bot.send_message(
                        chat_id=tasks[0].chat_id,
                        text=f"{html.escape(mention)}, please /start me in DM for private check-ins.",
                    )
                continue

            m.ignored_nudge_count += 1
            session.add(
                NudgeLog(
                    member_id=m.telegram_user_id,
                    task_ids=",".join(str(tid) for tid in decision.task_ids),
                    channel=decision.channel.value,
                    trigger=decision.trigger.value,
                    escalation_level=decision.escalation_level,
                    reason=decision.reason,
                    sent_at=now,
                    idempotency_key=decision.idempotency_key,
                )
            )
            sent_count += 1

    return sent_count


async def run_digest_job(deps: BotDeps, bot: Bot) -> int:
    """Post daily digest to each configured group if content changed."""
    now = deps.clock.now()
    posted = 0
    with deps.db.session() as session:
        configs = list(session.scalars(select(ProjectConfig)).all())
        for cfg in configs:
            body, content_hash = digest_service.build_digest_html(
                session, chat_id=cfg.chat_id, now=now, since=cfg.last_digest_at
            )
            if not digest_service.should_post_digest(
                session, chat_id=cfg.chat_id, content_hash=content_hash
            ):
                continue
            await bot.send_message(chat_id=cfg.chat_id, text=body, parse_mode=ParseMode.HTML)
            digest_service.mark_digest_posted(
                session, chat_id=cfg.chat_id, content_hash=content_hash, now=now
            )
            posted += 1
    return posted


async def _tick_cb(context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    await run_nudge_tick(deps, context.bot, is_checkin_window=False)


async def _checkin_cb(context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    await run_nudge_tick(deps, context.bot, is_checkin_window=True)


async def _digest_cb(context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    await run_digest_job(deps, context.bot)


def _parse_time(hhmm: str) -> time:
    h, m = hhmm.split(":")
    return time(hour=int(h), minute=int(m))


def schedule_jobs(app: Application, deps: BotDeps) -> None:
    """Register periodic jobs on the PTB JobQueue."""
    jq = app.job_queue
    if jq is None:
        logger.warning("JobQueue is not available; periodic jobs disabled.")
        return
    jq.run_repeating(_tick_cb, interval=deps.settings.scheduler_tick_seconds, first=30)
    jq.run_daily(_checkin_cb, time=_parse_time(deps.settings.checkin_time))
    jq.run_daily(_digest_cb, time=_parse_time(deps.settings.digest_time))
