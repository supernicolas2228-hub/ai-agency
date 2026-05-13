from __future__ import annotations

import base64
import json
import os
import urllib.parse
from typing import Optional

import aiohttp

from core.stateful_rotation import (
    KeyPool,
    ProviderError,
    gateway_aiohttp_connector,
    gateway_request_lock,
    parse_key_list,
)


def _http_timeout_total(*, media_min: float = 120.0) -> float:
    t = float(os.getenv("GATEWAY_CHAT_TIMEOUT_SECONDS", "90"))
    m = float(os.getenv("GATEWAY_MEDIA_TIMEOUT_SECONDS", "0") or "0")
    if m > 0:
        return m
    return max(t, media_min)


class ImageGateway:
    def __init__(
        self,
        provider: str,
        model: str,
        base_url: str,
        keys_raw: str,
        cooldown_seconds: int,
        retry_attempts: int,
    ) -> None:
        self.provider = provider.lower().strip()
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.retry_attempts = retry_attempts
        keys = parse_key_list(keys_raw)
        self.pool: Optional[KeyPool] = KeyPool("image_pool", keys, cooldown_seconds=cooldown_seconds) if keys else None

    async def generate(self, prompt: str, size: str = "1024x1024") -> bytes:
        if self.provider == "pollinations":
            return await self._pollinations_generate(prompt)
        if self.provider in {"openai", "nano_banana_2"}:
            return await self._openai_images_generate(prompt, size)
        raise RuntimeError(f"Unsupported IMAGE_PROVIDER '{self.provider}'")

    async def generate_video(self, prompt: str, duration_seconds: int = 8) -> str:
        if self.provider not in {"openai", "veo_3_1"}:
            raise RuntimeError(f"Unsupported VIDEO provider '{self.provider}'")
        if not self.pool:
            raise RuntimeError("VIDEO_KEYS is empty for current video provider")
        last_error: Exception | None = None
        attempts = max(self.retry_attempts, len(self.pool.entries))
        for _ in range(attempts):
            key = await self.pool.get_key()
            try:
                return await self._openai_video_generate_with_key(prompt, duration_seconds, key)
            except ProviderError as exc:
                last_error = exc
                await self.pool.mark_error(key=key, status_code=exc.status_code, body=exc.body)
                if exc.status_code == 429:
                    import asyncio

                    await asyncio.sleep(8)
                continue
            except Exception as exc:  # pylint: disable=broad-except
                last_error = exc
                continue
        raise RuntimeError(f"Video generation failed after key rotation: {last_error}")

    async def _pollinations_generate(self, prompt: str) -> bytes:
        encoded = urllib.parse.quote(prompt)
        url = f"https://image.pollinations.ai/prompt/{encoded}"
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=_http_timeout_total())) as session:
            async with session.get(url) as response:
                if response.status >= 400:
                    raise RuntimeError(f"Pollinations error {response.status}")
                return await response.read()

    async def _openai_images_generate(self, prompt: str, size: str) -> bytes:
        if not self.pool:
            raise RuntimeError("IMAGE_KEYS is empty for openai image provider")
        last_error: Exception | None = None
        attempts = max(self.retry_attempts, len(self.pool.entries))
        for _ in range(attempts):
            key = await self.pool.get_key()
            try:
                return await self._openai_images_generate_with_key(prompt, size, key)
            except ProviderError as exc:
                last_error = exc
                await self.pool.mark_error(key=key, status_code=exc.status_code, body=exc.body)
                if exc.status_code == 429:
                    import asyncio

                    await asyncio.sleep(8)
                continue
            except Exception as exc:  # pylint: disable=broad-except
                last_error = exc
                continue
        raise RuntimeError(f"Image generation failed after key rotation: {last_error}")

    async def _openai_images_generate_with_key(self, prompt: str, size: str, key: str) -> bytes:
        payload = {
            "model": self.model,
            "prompt": prompt,
            "size": size,
            "response_format": "b64_json",
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        _conn = gateway_aiohttp_connector()
        with gateway_request_lock(key):
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=_http_timeout_total()),
                connector=_conn,
            ) as session:
                async with session.post(f"{self.base_url}/images/generations", headers=headers, json=payload) as response:
                    body = await response.text()
                    if response.status >= 400:
                        raise ProviderError(response.status, body)
                    data = json.loads(body)
                    first = data["data"][0]
                    if first.get("b64_json"):
                        return base64.b64decode(first["b64_json"])
                    if first.get("url"):
                        async with session.get(first["url"]) as image_response:
                            image_body = await image_response.read()
                            if image_response.status >= 400:
                                raise ProviderError(image_response.status, image_body[:300].decode("utf-8", "ignore"))
                            return image_body
                    raise RuntimeError(f"Image response has no b64_json/url: {body[:500]}")

    async def _openai_video_generate_with_key(self, prompt: str, duration_seconds: int, key: str) -> str:
        payload = {
            "model": self.model,
            "prompt": prompt,
            "duration": duration_seconds,
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        _conn = gateway_aiohttp_connector()
        with gateway_request_lock(key):
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=_http_timeout_total(media_min=180.0)),
                connector=_conn,
            ) as session:
                async with session.post(f"{self.base_url}/videos/generations", headers=headers, json=payload) as response:
                    body = await response.text()
                    if response.status >= 400:
                        raise ProviderError(response.status, body)
                    data = json.loads(body)
                    # OpenAI-compatible gateways usually return either direct video URL
                    # or an id for async tracking. We return URL if present, fallback to raw id.
                    if "data" in data and data["data"]:
                        first = data["data"][0]
                        if isinstance(first, dict):
                            if first.get("url"):
                                return str(first["url"])
                            if first.get("id"):
                                return str(first["id"])
                    if data.get("url"):
                        return str(data["url"])
                    if data.get("id"):
                        return str(data["id"])
                    return body[:800]
