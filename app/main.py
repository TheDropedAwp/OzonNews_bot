from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from loguru import logger

from app.admin.bot import AdminBot
from app.admin.services.admin_service import AdminService
from app.images.client import build_image_client
from app.config import Settings, load_config
from app.llm.openai_client import MockLLMClient, OpenAIClient
from app.models.db import init_db, make_engine, make_session_factory
from app.processing.pipeline import NewsPipeline
from app.repositories.posts import queued_posts
from app.scheduler.scheduler import PublicationScheduler
from app.telegram.listener import TelegramListener


def build_llm(settings: Settings):
    if settings.llm_provider.lower() == "mock": return MockLLMClient()
    if settings.llm_provider.lower() == "openai":
        if not settings.llm_api_key: raise RuntimeError("LLM_API_KEY is required for OpenAI")
        return OpenAIClient(settings.llm_api_key, settings.llm_model, settings.llm_request_delay_ms, settings.llm_base_url)
    raise ValueError(f"Unsupported LLM_PROVIDER: {settings.llm_provider}")


async def application(args: argparse.Namespace) -> None:
    settings, config = Settings(), load_config()
    Path("data").mkdir(exist_ok=True)
    engine = make_engine(settings.database_url)
    await init_db(engine)
    sessions = make_session_factory(engine)
    admin_service = AdminService(sessions, settings, config)
    await admin_service.ensure_defaults()
    settings.llm_model = await admin_service.active_model()
    listener = TelegramListener(settings, config.telegram_sources, sessions)
    pipeline = NewsPipeline(sessions, settings, config, build_llm(settings), build_image_client(settings))
    try:
        if args.command == "sync":
            count = await listener.sync(args.limit); logger.info("Sync completed; read {} messages", count)
        elif args.command == "process":
            summary = await pipeline.process_pending(); logger.info("Processed messages: {}", summary)
        elif args.command == "queue":
            async with sessions() as session:
                for post in await queued_posts(session): print(f"#{post.id} {post.destination}: {post.title}")
        elif args.command == "publish-test":
            scheduler = PublicationScheduler(sessions, settings, config); await scheduler.publish_best()
        elif args.command == "run":
            scheduler = PublicationScheduler(sessions, settings, config); scheduler.start()
            worker = asyncio.create_task(_worker(pipeline))
            admin_task: asyncio.Task[None] | None = None
            if settings.telegram_bot_token and settings.admin_ids:
                async def check_news(hours: int, progress) -> dict[str, int]:
                    stored = await listener.sync_since(hours, progress)
                    summary = await pipeline.process_pending(progress=progress)
                    return {"stored": stored, **summary}
                async def change_model(model: str) -> None:
                    settings.llm_model = model
                    pipeline.llm = build_llm(settings)
                admin_task = asyncio.create_task(AdminBot(settings.telegram_bot_token, settings.admin_ids, admin_service, settings, config, check_news, change_model).run())
            elif settings.telegram_bot_token:
                logger.warning("Admin panel disabled: set TELEGRAM_ADMIN_IDS to authorize operators")
            try:
                await listener.run()
            finally:
                worker.cancel()
                if admin_task: admin_task.cancel()
    finally:
        await engine.dispose()


async def _worker(pipeline: NewsPipeline) -> None:
    while True:
        try:
            await pipeline.process_pending()
        except Exception:
            logger.exception("Processing worker iteration failed; retrying in 10 seconds")
        await asyncio.sleep(10)


def main() -> None:
    parser = argparse.ArgumentParser(description="Marketplace news bot")
    commands = parser.add_subparsers(dest="command", required=True)
    sync = commands.add_parser("sync", help="Read recent Telegram posts")
    sync.add_argument("--limit", type=int, default=100)
    commands.add_parser("run", help="Listen and process Telegram posts")
    commands.add_parser("process", help="Process stored messages")
    commands.add_parser("queue", help="Show queued posts")
    commands.add_parser("publish-test", help="Run publication selection once")
    asyncio.run(application(parser.parse_args()))


if __name__ == "__main__": main()
