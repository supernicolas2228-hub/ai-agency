from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Dict, List, Tuple

import aiohttp

from core.key_manager import KeyManager

LOGGER = logging.getLogger("ai_agency.agent")


class BaseAgent:
    def __init__(self, name: str, role: str, system_prompt: str, model_type: str, key_manager: KeyManager) -> None:
        self.name = name
        self.role = role
        self.system_prompt = system_prompt
        self.model_type = model_type.lower()
        self.key_manager = key_manager

    async def run(self, task: str, context: List[dict]) -> str:
        chain = self.key_manager.agent_fallbacks.get(self.model_type, [])
        if not chain:
            raise RuntimeError(f"No model chain for {self.model_type}")

        last_error: Exception | None = None
        for provider, model in chain:
            for _ in range(self.key_manager.retry_attempts):
                try:
                    api_key = await self.key_manager.get_active_key(provider)
                    return await self._call_model(provider, model, api_key, task, context)
                except ProviderError as exc:
                    last_error = exc
                    self.key_manager.mark_key_error(exc.key, exc.status_code, provider)
                    if exc.status_code in (401, 403, 429):
                        continue
                    await asyncio.sleep(0.2)
                except Exception as exc:  # pylint: disable=broad-except
                    last_error = exc
                    await asyncio.sleep(0.2)
        raise RuntimeError(f"All providers failed for {self.name}: {last_error}")

    async def _call_model(
        self,
        provider: str,
        model: str,
        api_key: str,
        task: str,
        context: List[dict],
    ) -> str:
        if provider in {"openrouter", "groq", "cerebras", "github_models", "mistral"}:
            return await self._call_openai_compatible(provider, model, api_key, task, context)
        return f"[{self.name}] Задача принята: {task}\n(Provider={provider}, model={model})"

    async def _call_openai_compatible(
        self, provider: str, model: str, api_key: str, task: str, context: List[dict]
    ) -> str:
        base_url = self._provider_base_url(provider)
        if not base_url:
            return f"[{self.name}] Нет BASE_URL для {provider}, ответ-заглушка."

        messages = [{"role": "system", "content": self.system_prompt}] + context + [{"role": "user", "content": task}]
        payload = {"model": model, "messages": messages, "temperature": 0.3}
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45)) as session:
            async with session.post(f"{base_url}/chat/completions", headers=headers, json=payload) as response:
                body = await response.text()
                if response.status >= 400:
                    raise ProviderError(provider=provider, key=api_key, status_code=response.status, body=body)
                data = json.loads(body)
                content = data["choices"][0]["message"]["content"]
                LOGGER.info("%s => %s", provider, model)
                return content

    @staticmethod
    def _provider_base_url(provider: str) -> str:
        env_map: Dict[str, str] = {
            "openrouter": "OPENROUTER_BASE_URL",
            "groq": "GROQ_BASE_URL",
            "cerebras": "CEREBRAS_BASE_URL",
            "github_models": "GITHUB_MODELS_BASE_URL",
            "mistral": "MISTRAL_BASE_URL",
            "cohere": "COHERE_BASE_URL",
            "google_ai": "GOOGLE_AI_BASE_URL",
        }
        return os.getenv(env_map.get(provider, ""), "")


class ProviderError(Exception):
    def __init__(self, provider: str, key: str, status_code: int, body: str) -> None:
        super().__init__(f"{provider} {status_code}: {body[:180]}")
        self.provider = provider
        self.key = key
        self.status_code = status_code
        self.body = body
