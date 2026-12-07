from __future__ import annotations

import asyncio
import contextlib
import html
import json
import logging
from collections import defaultdict
from dataclasses import dataclass

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatType, ParseMode
from telegram.error import Forbidden, RetryAfter
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app.agent.brain import Brain, BrainError
from app.clock import Clock
from app.config import Settings
from app.domain.enums import AckStatus, Intent, TaskStatus
from app.domain.state_machine import InvalidTransitionError
from app.services import digest_service, task_service, trust_service
from app.storage.db import Database
from app.storage.models import Member, NudgeLog, PendingClarification, Task
from app.storage.repos import (
    OptimisticLockError,
    find_member_by_handle_or_name,
    get_or_create_member,
    get_or_create_project_config,
    is_update_processed,
    list_active_clarifications,
    list_member_open_tasks,
    list_open_tasks,
    mark_update_processed,
)

logger = logging.getLogger(__name__)


@dataclass
class BotDeps:
    settings: Settings
    db: Database
    clock: Clock
    brain: Brain
    chat_locks: dict[int, asyncio.Lock]

    @classmethod
    def create(cls, settings: Settings, db: Database, clock: Clock, brain: Brain) -> BotDeps:
        return cls(
            settings=settings,
            db=db,
            clock=clock,
            brain=brain,
            chat_locks=defaultdict(asyncio.Lock),
        )


async def safe_send(
    context: ContextTypes.DEFAULT_TYPE,
    deps: BotDeps,
    *,
    chat_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    parse_mode: str | None = None,
    member_id: int | None = None,
) -> bool:
    """Send a Telegram message, handling Forbidden (DM blocked) and RetryAfter."""
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
        return True
    except Forbidden:
        if member_id is not None:
            with deps.db.session() as session:
                m = session.get(Member, member_id)
                if m is not None:
                    m.dm_enabled = False
        logger.warning("DM blocked by user %s; marked dm_enabled=False", chat_id)
        return False
    except RetryAfter as exc:
        await asyncio.sleep(float(exc.retry_after) + 0.5)
        await context.bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
        )
        return True


def _is_allowed_chat(deps: BotDeps, update: Update) -> bool:
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None:
        return False
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        return not deps.settings.allowed_chat_ids or chat.id in deps.settings.allowed_chat_ids
    if chat.type == ChatType.PRIVATE:
        with deps.db.session() as session:
            return (
                session.get(Member, user.id) is not None
                or user.id == deps.settings.admin_user_id
            )
    return False


def _dedupe_and_register(deps: BotDeps, update: Update) -> bool:
    """Return True if update is new and should be processed."""
    with deps.db.session() as session:
        if is_update_processed(session, update.update_id):
            return False
        mark_update_processed(session, update.update_id, deps.clock.now())
        user = update.effective_user
        chat = update.effective_chat
        if user is not None:
            member = get_or_create_member(
                session,
                telegram_user_id=user.id,
                display_name=user.full_name,
                username=user.username,
                timezone=deps.settings.timezone,
            )
            if chat is not None and chat.type == ChatType.PRIVATE:
                member.dm_enabled = True
        if chat is not None and chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
            get_or_create_project_config(
                session,
                chat_id=chat.id,
                checkin_time=deps.settings.checkin_time,
                digest_time=deps.settings.digest_time,
                timezone=deps.settings.timezone,
            )
        return True


def _ack_keyboard(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Accept", callback_data=f"ack:{task_id}:accepted"),
                InlineKeyboardButton("Can't take it", callback_data=f"ack:{task_id}:declined"),
                InlineKeyboardButton("Need info", callback_data=f"ack:{task_id}:needs_info"),
            ]
        ]
    )


def _review_keyboard(task_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Approve", callback_data=f"review:{task_id}:approve"),
                InlineKeyboardButton("Reject", callback_data=f"review:{task_id}:reject"),
            ]
        ]
    )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    if not _dedupe_and_register(deps, update):
        return
    if update.effective_message:
        await update.effective_message.reply_text(
            "Hi! I'm your Agentic PM. DMs are now enabled for check-ins and task updates. "
            "Use /mytasks or /help anytime."
        )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    if not _dedupe_and_register(deps, update):
        return
    if update.effective_message:
        await update.effective_message.reply_text(
            "Commands:\n"
            "/task <title> - Create a task\n"
            "/done <id> - Mark task done / submit for review\n"
            "/blocked <id> <reason> - Mark task blocked\n"
            "/assign <id> @user - Assign a task\n"
            "/mytasks - List your open tasks\n"
            "/status - Show project digest\n"
            "/undo - Revert my last action\n"
        )


async def cmd_mytasks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    if not _dedupe_and_register(deps, update):
        return
    user = update.effective_user
    if user is None or update.effective_message is None:
        return
    with deps.db.session() as session:
        tasks = list_member_open_tasks(session, user.id)
        if not tasks:
            await update.effective_message.reply_text("You have no open tasks.")
            return
        lines = [f"#{t.id} [{t.status}] {t.title}" for t in tasks]
    await update.effective_message.reply_text("\n".join(lines))


async def cmd_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    if not _is_allowed_chat(deps, update) or not _dedupe_and_register(deps, update):
        return
    chat = update.effective_chat
    if chat is None or update.effective_message is None:
        return
    with deps.db.session() as session:
        body, _ = digest_service.build_digest_html(session, chat_id=chat.id, now=deps.clock.now())
    await update.effective_message.reply_text(body, parse_mode=ParseMode.HTML)


async def cmd_undo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    if not _is_allowed_chat(deps, update) or not _dedupe_and_register(deps, update):
        return
    user = update.effective_user
    if user is None or update.effective_message is None:
        return
    with deps.db.session() as session:
        msg = task_service.undo_last_action(session, clock=deps.clock, actor_id=user.id)
    await update.effective_message.reply_text(msg or "Nothing to undo.")


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    if not _is_allowed_chat(deps, update) or not _dedupe_and_register(deps, update):
        return
    user = update.effective_user
    msg = update.effective_message
    if user is None or msg is None:
        return
    if not context.args or not context.args[0].lstrip("#").isdigit():
        await msg.reply_text("Usage: /done <task_id> [proof]")
        return
    task_id = int(context.args[0].lstrip("#"))
    proof = " ".join(context.args[1:]).strip() or None
    try:
        with deps.db.session() as session:
            task = session.get(Task, task_id)
            if task is None:
                await msg.reply_text(f"Task #{task_id} not found.")
                return
            updated = task_service.handle_done_claim(
                session, clock=deps.clock, task=task, claimant_id=user.id, proof_text=proof
            )
            status_val = updated.status
            creator_id = updated.created_by
            prio = updated.priority
        if status_val == TaskStatus.DONE.value:
            await msg.reply_text(f"#{task_id} marked done.")
        else:
            await msg.reply_text(
                f"#{task_id} moved to in_review. Please share a 1-line proof/link if you haven't."
            )
            if prio == "high":
                await safe_send(
                    context,
                    deps,
                    chat_id=creator_id,
                    text=f"High-priority task #{task_id} is ready for review.",
                    reply_markup=_review_keyboard(task_id),
                    member_id=creator_id,
                )
    except (InvalidTransitionError, OptimisticLockError) as exc:
        await msg.reply_text(str(exc))


async def cmd_blocked(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    if not _is_allowed_chat(deps, update) or not _dedupe_and_register(deps, update):
        return
    user = update.effective_user
    msg = update.effective_message
    if user is None or msg is None:
        return
    if not context.args or not context.args[0].lstrip("#").isdigit():
        await msg.reply_text("Usage: /blocked <task_id> <reason>")
        return
    task_id = int(context.args[0].lstrip("#"))
    reason = " ".join(context.args[1:]).strip() or "Blocked"
    try:
        with deps.db.session() as session:
            task = session.get(Task, task_id)
            if task is None:
                await msg.reply_text(f"Task #{task_id} not found.")
                return
            if task.status == TaskStatus.TODO.value:
                task = task_service.transition_task_status(
                    session,
                    clock=deps.clock,
                    task=task,
                    target=TaskStatus.IN_PROGRESS,
                    actor_id=user.id,
                )
            task_service.transition_task_status(
                session,
                clock=deps.clock,
                task=task,
                target=TaskStatus.BLOCKED,
                actor_id=user.id,
                blocker_reason=reason,
            )
        await msg.reply_text(
            f"#{task_id} marked blocked. Who can unblock this, and when do you expect it resolved?"
        )
    except (InvalidTransitionError, OptimisticLockError) as exc:
        await msg.reply_text(str(exc))


async def cmd_assign(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    if not _is_allowed_chat(deps, update) or not _dedupe_and_register(deps, update):
        return
    user = update.effective_user
    msg = update.effective_message
    if user is None or msg is None or len(context.args) < 2:
        if msg:
            await msg.reply_text("Usage: /assign <task_id> @username")
        return
    if not context.args[0].lstrip("#").isdigit():
        await msg.reply_text("Usage: /assign <task_id> @username")
        return
    task_id = int(context.args[0].lstrip("#"))
    handle = context.args[1]
    with deps.db.session() as session:
        task = session.get(Task, task_id)
        if task is None:
            await msg.reply_text(f"Task #{task_id} not found.")
            return
        matches = find_member_by_handle_or_name(session, handle)
        if not matches:
            await msg.reply_text(f"Could not find member '{handle}'.")
            return
        assignee = matches[0]
        task_service.assign_task(
            session, clock=deps.clock, task=task, assignee_id=assignee.telegram_user_id, actor_id=user.id
        )
        assignee_id = assignee.telegram_user_id
        dm_ok = assignee.dm_enabled
        title = task.title
    await msg.reply_text(f"Assigned #{task_id} to {assignee.display_name}.")
    if dm_ok:
        await safe_send(
            context,
            deps,
            chat_id=assignee_id,
            text=f"You were assigned #{task_id}: {title}",
            reply_markup=_ack_keyboard(task_id),
            member_id=assignee_id,
        )


async def cmd_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    if not _is_allowed_chat(deps, update) or not _dedupe_and_register(deps, update):
        return
    msg = update.effective_message
    if msg is None:
        return
    title = " ".join(context.args).strip()
    if not title:
        await msg.reply_text("Usage: /task <title>")
        return
    await _handle_natural_message(update, context, deps, override_text=f"task: {title}")


async def cmd_debug(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    user = update.effective_user
    msg = update.effective_message
    if user is None or msg is None or user.id != deps.settings.admin_user_id:
        return
    with deps.db.session() as session:
        open_tasks = list_open_tasks(session)
    await msg.reply_text(f"Debug: {len(open_tasks)} open task(s), FAKE_LLM={deps.settings.fake_llm}")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    if not _is_allowed_chat(deps, update) or not _dedupe_and_register(deps, update):
        return
    msg = update.effective_message
    chat = update.effective_chat
    if msg is None or chat is None or not msg.text:
        return

    bot_username = (context.bot.username or "").lower()
    is_private = chat.type == ChatType.PRIVATE
    is_reply_to_bot = (
        msg.reply_to_message is not None
        and msg.reply_to_message.from_user is not None
        and msg.reply_to_message.from_user.id == context.bot.id
    )
    is_mentioned = bool(bot_username and f"@{bot_username}" in msg.text.lower())

    if not (is_private or is_reply_to_bot or is_mentioned):
        # Ignore unaddressed group chatter to save LLM tokens and respect privacy
        return

    await _handle_natural_message(update, context, deps, override_text=msg.text)


async def _handle_natural_message(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    deps: BotDeps,
    *,
    override_text: str,
) -> None:
    chat = update.effective_chat
    user = update.effective_user
    msg = update.effective_message
    if chat is None or user is None or msg is None:
        return

    lock = deps.chat_locks[chat.id]
    async with lock:
        with deps.db.session() as session:
            # Check pending clarifications first
            pending = list_active_clarifications(
                session, chat_id=chat.id, user_id=user.id, now=deps.clock.now()
            )
            if pending:
                clarif = pending[0]
                clarif.resolved = True
                if clarif.kind == "capture":
                    payload = json.loads(clarif.payload_json)
                    title = payload.get("title") or override_text.strip()
                    task = task_service.create_task(
                        session,
                        clock=deps.clock,
                        chat_id=chat.id,
                        title=title,
                        created_by=user.id,
                        source="clarification",
                    )
                    await msg.reply_text(f"#{task.id} {task.title} created.")
                    return

            open_tasks = list_open_tasks(session, chat_id=chat.id)
            snapshot = "\n".join(f"#{t.id} [{t.status}] {t.title}" for t in open_tasks[:20]) or "None"

        try:
            interp = await deps.brain.interpret(
                message_text=override_text,
                sender_name=user.full_name,
                snapshot_text=snapshot,
                now=deps.clock.now(),
            )
        except BrainError:
            await msg.reply_text("Noted, but I couldn't process that fully.")
            return

        logger.info(
            "Agent decision: user=%s intent=%s task_id=%s confidence=%.2f",
            user.id,
            interp.intent.value,
            interp.task_id,
            interp.confidence,
        )

        if interp.intent == Intent.CHATTER:
            return

        if interp.intent == Intent.NEW_TASK:
            if interp.confidence < deps.settings.confidence_threshold or not interp.title:
                with deps.db.session() as session:
                    task_service.create_pending_clarification(
                        session,
                        clock=deps.clock,
                        chat_id=chat.id,
                        user_id=user.id,
                        kind="capture",
                        payload_json=json.dumps({"title": interp.title or ""}),
                        expiry_hours=deps.settings.clarification_expiry_hours,
                        message_id=msg.message_id,
                    )
                await msg.reply_text(
                    interp.clarifying_question or "Could you clarify the task details?"
                )
                return

            with deps.db.session() as session:
                dups = task_service.find_similar_open_tasks(
                    session, chat_id=chat.id, title=interp.title
                )
                if dups:
                    clarif = task_service.create_pending_clarification(
                        session,
                        clock=deps.clock,
                        chat_id=chat.id,
                        user_id=user.id,
                        kind="duplicate",
                        payload_json=json.dumps(
                            {
                                "title": interp.title,
                                "assignee": interp.assignee,
                                "priority": interp.priority.value,
                                "dup_id": dups[0].id,
                            }
                        ),
                        expiry_hours=deps.settings.clarification_expiry_hours,
                    )
                    kb = InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    "Same task", callback_data=f"dup:same:{clarif.id}"
                                ),
                                InlineKeyboardButton(
                                    "New task", callback_data=f"dup:new:{clarif.id}"
                                ),
                            ]
                        ]
                    )
                    await msg.reply_text(
                        f"This looks like #{dups[0].id} ({dups[0].title}). Same task or new?",
                        reply_markup=kb,
                    )
                    return

                assignee_id: int | None = None
                assignee_label = "Unowned"
                if interp.assignee:
                    matches = find_member_by_handle_or_name(session, interp.assignee)
                    if len(matches) == 1:
                        assignee_id = matches[0].telegram_user_id
                        assignee_label = matches[0].display_name

                task = task_service.create_task(
                    session,
                    clock=deps.clock,
                    chat_id=chat.id,
                    title=interp.title,
                    created_by=user.id,
                    assignee_id=assignee_id,
                    priority=interp.priority,
                    due_date=interp.due_date,
                    source_message_id=msg.message_id,
                    source="llm",
                    confidence=interp.confidence,
                )
                due_str = (
                    f" · due {task.due_date.strftime('%a')}"
                    if task.due_date
                    else (" · no due date" if interp.due_date_unresolved else "")
                )
                await msg.reply_text(f"#{task.id} {task.title} · {assignee_label}{due_str}")
                return

        if interp.intent == Intent.STATUS_UPDATE and interp.task_id is not None:
            with deps.db.session() as session:
                task = session.get(Task, interp.task_id)
                if task is None:
                    await msg.reply_text(f"Task #{interp.task_id} not found.")
                    return
                updated, substantive = task_service.record_progress_update(
                    session,
                    clock=deps.clock,
                    task=task,
                    member_id=user.id,
                    text=override_text,
                    confidence=interp.confidence,
                )
                await msg.reply_text(
                    f"Updated #{updated.id} ({updated.status})"
                    + (" [substantive]" if substantive else "")
                )
                return

        if interp.intent == Intent.QUESTION and interp.reply_text:
            await msg.reply_text(interp.reply_text)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    query = update.callback_query
    if query is None or query.data is None:
        return
    await query.answer()
    if not _dedupe_and_register(deps, update):
        return

    parts = query.data.split(":")
    kind = parts[0]
    user = update.effective_user
    if user is None:
        return

    if kind == "ack" and len(parts) == 3:
        task_id = int(parts[1])
        ack_val = AckStatus(parts[2])
        with deps.db.session() as session:
            task = session.get(Task, task_id)
            if task is None:
                await query.edit_message_text("Task not found.")
                return
            if task.ack_status == ack_val.value:
                await query.edit_message_text(f"#{task_id} already {ack_val.value}.")
                return
            task_service.ack_task(
                session, clock=deps.clock, task=task, actor_id=user.id, ack=ack_val
            )
        await query.edit_message_text(f"#{task_id} marked {ack_val.value}.")
        return

    if kind == "dup" and len(parts) == 3:
        choice, clarif_id = parts[1], int(parts[2])
        with deps.db.session() as session:
            clarif = session.get(PendingClarification, clarif_id)
            if clarif is None or clarif.resolved:
                await query.edit_message_text("Already handled.")
                return
            clarif.resolved = True
            payload = json.loads(clarif.payload_json)
            if choice == "same":
                await query.edit_message_text(f"Linked to existing #{payload['dup_id']}.")
                return
            task = task_service.create_task(
                session,
                clock=deps.clock,
                chat_id=clarif.chat_id,
                title=payload["title"],
                created_by=clarif.user_id,
                source="dup_override",
            )
        await query.edit_message_text(f"Created new task #{task.id}: {task.title}")
        return

    if kind == "review" and len(parts) == 3:
        task_id, decision = int(parts[1]), parts[2]
        with deps.db.session() as session:
            task = session.get(Task, task_id)
            if task is None:
                await query.edit_message_text("Task not found.")
                return
            if user.id not in (task.created_by, deps.settings.admin_user_id):
                await query.answer("Only the creator or admin can review.", show_alert=True)
                return
            target = TaskStatus.DONE if decision == "approve" else TaskStatus.IN_PROGRESS
            if task.status == target.value:
                await query.edit_message_text(f"#{task_id} already {target.value}.")
                return
            if task.status == TaskStatus.TODO.value:
                task = task_service.transition_task_status(
                    session,
                    clock=deps.clock,
                    task=task,
                    target=TaskStatus.IN_PROGRESS,
                    actor_id=user.id,
                )
            try:
                task_service.transition_task_status(
                    session, clock=deps.clock, task=task, target=target, actor_id=user.id
                )
            except InvalidTransitionError as exc:
                await query.edit_message_text(str(exc))
                return
            if decision == "reject" and task.assignee_id:
                trust_service.record_reopen_signal(session, member_id=task.assignee_id)
        await query.edit_message_text(f"#{task_id} {decision}d -> {target.value}.")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("Unhandled error while processing update %s", update, exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        with contextlib.suppress(Exception):
            await update.effective_message.reply_text(
                "Something went wrong on my end. Please try again."
            )


async def cmd_admin_state(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    deps: BotDeps = context.application.bot_data["deps"]
    user = update.effective_user
    msg = update.effective_message
    if user is None or msg is None or user.id != deps.settings.admin_user_id:
        return
    with deps.db.session() as session:
        open_tasks = list_open_tasks(session)
        members = {m.telegram_user_id: m for m in session.query(Member).all()}
        lines = ["<b>Admin State</b>"]
        for t in open_tasks:
            owner = members.get(t.assignee_id) if t.assignee_id else None
            owner_name = owner.display_name if owner else "Unowned"
            lines.append(f"• #{t.id} [{t.status}] {html.escape(t.title)} — {html.escape(owner_name)}")
        lines.append("\n<b>Members</b>")
        for m in members.values():
            last_nudge = (
                session.query(NudgeLog)
                .filter(NudgeLog.member_id == m.telegram_user_id)
                .order_by(NudgeLog.id.desc())
                .first()
            )
            lvl = last_nudge.escalation_level if last_nudge and last_nudge.responded_at is None else 0
            lines.append(
                f"• {html.escape(m.display_name)}: level={lvl}, "
                f"ignored={m.ignored_nudge_count}, trust={m.trust_score}"
            )
    await msg.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


def register_handlers(app: Application, deps: BotDeps) -> None:
    app.bot_data["deps"] = deps
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("task", cmd_task))
    app.add_handler(CommandHandler("done", cmd_done))
    app.add_handler(CommandHandler("blocked", cmd_blocked))
    app.add_handler(CommandHandler("assign", cmd_assign))
    app.add_handler(CommandHandler("mytasks", cmd_mytasks))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("undo", cmd_undo))
    app.add_handler(CommandHandler("debug", cmd_debug))
    app.add_handler(CommandHandler("admin_state", cmd_admin_state))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_error_handler(error_handler)
    _ = html.escape  # keep html imported for future formatting helpers
