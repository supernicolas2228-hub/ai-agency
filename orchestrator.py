from __future__ import annotations

import asyncio
import logging
import os
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

from agents.coder import CoderAgent
from agents.designer import DesignerAgent
from agents.marketer import MarketerAgent
from core.context_store import ContextStore
from core.key_manager import KeyManager
from core.router import Router


def setup_logging(root: Path) -> None:
    logs_dir = root / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(logs_dir / "errors.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


@dataclass
class AgentResponse:
    agent_name: str
    text: str


class Orchestrator:
    def __init__(self, env_file: str = ".env") -> None:
        load_dotenv(env_file)
        self.root = Path(env_file).resolve().parent
        setup_logging(self.root)
        self.logger = logging.getLogger("ai_agency.orchestrator")

        self.key_manager = KeyManager(env_file=env_file)
        self.context_store = ContextStore(max_messages=40)
        self.router = Router()
        self.coder = CoderAgent(self.key_manager)
        self.designer = DesignerAgent(self.key_manager)
        self.marketer = MarketerAgent(self.key_manager)

    async def handle_text(self, session_id: str, text: str) -> AgentResponse:
        self.context_store.add_message(session_id, "user", text)
        route = self.router.route(text)
        context = self.context_store.get_context(session_id)
        if route == "coder":
            out = await self.coder.run(text, context)
            agent = self.coder.name
        elif route == "designer":
            out = await self.designer.run(text, context)
            agent = self.designer.name
        elif route == "marketer":
            out = await self.marketer.run(text, context)
            agent = self.marketer.name
        else:
            out = await self._council_mode(text, context)
            agent = "Совещание агентов"

        self.context_store.add_message(session_id, "assistant", out)
        return AgentResponse(agent_name=agent, text=out)

    async def _council_mode(self, text: str, context: list[dict]) -> str:
        mini_prompt = f"Коротко дай рекомендацию (до 4 пунктов): {text}"
        coder_ans = await self.coder.run(mini_prompt, context)
        stage_2_ctx = context + [{"role": "assistant", "content": f"Сэм предложил: {coder_ans}"}]
        designer_ans = await self.designer.run(
            "Учитывай предложение Сэма и предложи дизайн-сторону решения.", stage_2_ctx
        )
        stage_3_ctx = stage_2_ctx + [{"role": "assistant", "content": f"Элис предложила: {designer_ans}"}]
        marketer_ans = await self.marketer.run(
            "Учитывай предложения Сэма и Элис, добавь маркетинговый план.", stage_3_ctx
        )
        return (
            f"Сэм (Кодер):\n{coder_ans}\n\n"
            f"Элис (Дизайнер):\n{designer_ans}\n\n"
            f"Макс (Маркетолог):\n{marketer_ans}\n\n"
            "Итог: используйте комбинированный план из трёх рекомендаций выше."
        )

    def shutdown(self) -> None:
        self.logger.info("Saving key manager state...")
        self.key_manager.save_state()


async def _stdin_loop(orchestrator: Orchestrator) -> None:
    print("AI Agency orchestrator started. Type message (Ctrl+C to stop):")
    while True:
        text = await asyncio.to_thread(input, "> ")
        response = await orchestrator.handle_text("cli-session", text)
        print(f"[{response.agent_name}] {response.text}\n")


def _install_signal_handlers(orchestrator: Orchestrator) -> None:
    def _handler(_sig, _frame):
        orchestrator.shutdown()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _handler)
    signal.signal(signal.SIGTERM, _handler)


if __name__ == "__main__":
    env_file = os.getenv("AI_AGENCY_ENV_FILE", ".env")
    orch = Orchestrator(env_file=env_file)
    _install_signal_handlers(orch)
    try:
        asyncio.run(_stdin_loop(orch))
    finally:
        orch.shutdown()
