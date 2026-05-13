from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from orchestrator import Orchestrator

LOGGER = logging.getLogger("ai_agency.telegram")


class TelegramAgencyBot:
    def __init__(self, env_file: str = ".env") -> None:
        load_dotenv(env_file)
        self.orchestrator = Orchestrator(env_file=env_file)
        self.token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        if not self.token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is empty")

        self.application = Application.builder().token(self.token).build()
        self.application.add_handler(CommandHandler("start", self.cmd_start))
        self.application.add_handler(CommandHandler("status", self.cmd_status))
        self.application.add_handler(CommandHandler("keys", self.cmd_keys))
        self.application.add_handler(CommandHandler("reload", self.cmd_reload))
        self.application.add_handler(MessageHandler(filters.PHOTO, self.handle_photo))
        self.application.add_handler(MessageHandler(filters.VIDEO, self.handle_video))
        self.application.add_handler(MessageHandler(filters.Document.ALL, self.handle_document))
        self.application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_text))

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        stats = self.orchestrator.key_manager.get_stats()
        active_total = sum(v["counts"]["active"] for v in stats.values())
        await update.message.reply_text(
            f"AI Agency online.\nАктивных ключей: {active_total}\nКоманды: /status /keys /reload"
        )

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        stats = self.orchestrator.key_manager.get_stats()
        lines = [f"{p}: active={s['counts']['active']} total={s['total']}" for p, s in stats.items()]
        await update.message.reply_text("\n".join(lines))

    async def cmd_keys(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        stats = self.orchestrator.key_manager.get_stats()
        lines = []
        for provider, st in stats.items():
            c = st["counts"]
            lines.append(
                f"{provider}: active={c['active']}, cooldown={c['cooling_down']}, "
                f"limited={c['rate_limited']}, exhausted={c['exhausted']}"
            )
        await update.message.reply_text("\n".join(lines))

    async def cmd_reload(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        self.orchestrator.key_manager.reload_keys()
        await update.message.reply_text("Ключи перезагружены без рестарта.")

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        if not update.message or not update.message.text:
            return
        session_id = str(update.effective_chat.id)
        response = await self.orchestrator.handle_text(session_id, update.message.text)
        await update.message.reply_text(f"[{response.agent_name}]\n{response.text}")

    async def handle_photo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        text = "Проанализируй этот скриншот как UI-референс и предложи улучшения."
        session_id = str(update.effective_chat.id)
        response = await self.orchestrator.handle_text(session_id, text)
        await update.message.reply_text(f"[{response.agent_name}] {response.text}")

    async def handle_video(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        text = "Видео получено. Оцени интерфейс по ключевым кадрам и предложи UI/UX правки."
        session_id = str(update.effective_chat.id)
        response = await self.orchestrator.handle_text(session_id, text)
        await update.message.reply_text(f"[{response.agent_name}] {response.text}")

    async def handle_document(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        text = "Документ получен. Выдели главное и предложи план действий."
        session_id = str(update.effective_chat.id)
        response = await self.orchestrator.handle_text(session_id, text)
        await update.message.reply_text(f"[{response.agent_name}] {response.text}")

    def run(self) -> None:
        self.application.run_polling()


if __name__ == "__main__":
    load_dotenv(".env")
    root = Path(".")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.FileHandler(root / "logs" / "errors.log", encoding="utf-8"), logging.StreamHandler()],
    )
    bot = TelegramAgencyBot(env_file=".env")
    bot.run()
