from __future__ import annotations

import logging
import sys

from telegram.ext import ApplicationBuilder

from app.agent.brain import Brain, CrewAIBrain, FakeBrain
from app.clock import SystemClock
from app.config import Settings, get_settings
from app.scheduler.jobs import schedule_jobs
from app.storage.db import Database
from app.telegram.handlers import BotDeps, register_handlers


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        stream=sys.stdout,
    )


def build_brain(settings: Settings) -> Brain:
    if settings.fake_llm or not settings.llm_api_key:
        return FakeBrain()
    return CrewAIBrain(
        model=settings.llm_model,
        api_key=settings.llm_api_key,
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )


def main() -> None:
    configure_logging()
    settings = get_settings()
    db = Database(settings.database_url)
    db.init()
    clock = SystemClock()
    brain = build_brain(settings)
    deps = BotDeps.create(settings=settings, db=db, clock=clock, brain=brain)

    if not settings.telegram_bot_token:
        logging.getLogger(__name__).warning(
            "TELEGRAM_BOT_TOKEN is empty; exiting cleanly after DB & brain initialization."
        )
        return

    app = ApplicationBuilder().token(settings.telegram_bot_token).build()
    register_handlers(app, deps)
    schedule_jobs(app, deps)
    app.run_polling(drop_pending_updates=False)


if __name__ == "__main__":
    main()
