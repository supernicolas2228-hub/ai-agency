from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import json
import logging
import os
import ssl
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Union

import aiohttp

LOGGER = logging.getLogger("ai_agency.stateful_rotation")

try:
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover - Windows/local dev only
    fcntl = None


def gateway_aiohttp_connector() -> Optional[aiohttp.BaseConnector]:
    """
    Если GATEWAY_SSL_VERIFY=false — отключить проверку сертификата HTTPS для шлюза (временная мера).
    Не устраняет серверный TLS alert «unrecognized name» — тогда нужен другой домен от провайдера.
    """
    raw = os.getenv("GATEWAY_SSL_VERIFY", "true").strip().lower()
    if raw in ("1", "true", "yes", "on", ""):
        return None
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE
    return aiohttp.TCPConnector(ssl=ssl_ctx)


def _gateway_lock_path_for_key(api_key: Optional[str]) -> str:
    """Один общий lock при одном ключе; отдельный файл на каждый ключ — до N параллельных запросов при N STA-ключах."""
    base = os.getenv("GATEWAY_LOCK_FILE", "/tmp/ai_agency_freetheai.lock").strip()
    bp = Path(base)
    if not api_key:
        return str(bp)
    h = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
    return str(bp.parent / f"{bp.stem}_{h}{bp.suffix}")


@contextmanager
def gateway_request_lock(api_key: Optional[str] = None):
    """
    STA-ключи часто дают concurrency=1 на ключ. Глобальный lock на всех ботов сводил на нет
    второй ключ — теперь блокировка по хешу api_key: разные ключи = разные lock-файлы.

    Отключить любую сериализацию: GATEWAY_SERIALIZE_REQUESTS=false (риск 429 на одном ключе).
    """
    raw = os.getenv("GATEWAY_SERIALIZE_REQUESTS", "true").strip().lower()
    if raw in ("0", "false", "no", "off") or fcntl is None:
        yield
        return

    lock_path = _gateway_lock_path_for_key(api_key)
    timeout = float(os.getenv("GATEWAY_LOCK_TIMEOUT_SECONDS", "240"))
    start = time.time()
    with open(lock_path, "w", encoding="utf-8") as lock_file:
        while True:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() - start > timeout:
                    raise TimeoutError("Timed out waiting for FreeTheAI gateway lock")
                time.sleep(0.25)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


@dataclass
class KeyEntry:
    value: str
    status: str = "active"
    cooldown_until: float = 0.0
    last_error: str = ""
    used_count: int = 0


class KeyPool:
    """Stateful rotation for a single model/provider key pool."""

    def __init__(self, model_id: str, keys: List[str], cooldown_seconds: int = 60) -> None:
        if not keys:
            raise ValueError(f"KeyPool '{model_id}' received empty keys")
        self.model_id = model_id
        self.cooldown_seconds = cooldown_seconds
        self.entries: List[KeyEntry] = [KeyEntry(value=k) for k in keys]
        # Разные PM2-процессы иначе все начинали с ключа #0 — один ключ ловил пачку запросов.
        role = os.getenv("SWARM_SINGLE_AGENT", "").strip().lower()
        tag = f"{role}:{model_id}".encode("utf-8")
        stable = int(hashlib.md5(tag).hexdigest(), 16)
        self._cursor = stable % len(keys)
        self._lock = asyncio.Lock()

    async def get_key(self) -> str:
        async with self._lock:
            self._refresh_cooldowns()
            total = len(self.entries)
            for step in range(total):
                idx = (self._cursor + step) % total
                entry = self.entries[idx]
                if entry.status == "active":
                    entry.used_count += 1
                    self._cursor = (idx + 1) % total
                    return entry.value
            raise RuntimeError(f"All keys unavailable for pool '{self.model_id}'")

    async def mark_error(self, key: str, status_code: int, body: str = "") -> None:
        async with self._lock:
            entry = next((x for x in self.entries if x.value == key), None)
            if not entry:
                return
            entry.last_error = f"{status_code}:{body[:120]}"
            if len(self.entries) == 1:
                # Один STA-ключ нельзя «выключать» после 429/502: иначе следующий запрос сразу падает
                # All keys unavailable. Ошибка остаётся в last_error, но ключ пробуем снова позже.
                entry.status = "active"
                entry.cooldown_until = 0.0
            elif status_code == 429:
                entry.status = "cooling_down"
                entry.cooldown_until = time.time() + self.cooldown_seconds
            elif status_code in (401, 403):
                # Раньше ставили exhausted «навсегда» — один неверный URL/модель блокировал ключ до ручного удаления state.
                entry.status = "cooling_down"
                entry.cooldown_until = time.time() + max(120, self.cooldown_seconds * 2)
            else:
                entry.status = "cooling_down"
                entry.cooldown_until = time.time() + min(20, self.cooldown_seconds)

    def _refresh_cooldowns(self) -> None:
        now = time.time()
        for entry in self.entries:
            if entry.status == "cooling_down" and now >= entry.cooldown_until:
                entry.status = "active"
                entry.cooldown_until = 0.0

    def stats(self) -> Dict[str, int]:
        self._refresh_cooldowns()
        out = {"active": 0, "cooling_down": 0, "exhausted": 0}
        for entry in self.entries:
            out[entry.status] = out.get(entry.status, 0) + 1
        out["total"] = len(self.entries)
        return out

    def dump_state(self) -> dict:
        return {
            "cursor": self._cursor,
            "entries": [
                {
                    "value": e.value,
                    "status": e.status,
                    "cooldown_until": e.cooldown_until,
                    "last_error": e.last_error,
                    "used_count": e.used_count,
                }
                for e in self.entries
            ],
        }

    def restore_state(self, payload: dict) -> None:
        if not payload:
            return
        # Курсор с диска не поднимаем: между PM2-процессами он «схлопывался» в одну фазу ротации.
        # Состояние ключей (cooldown / ошибки) важнее.
        known = {e.value: e for e in self.entries}
        for row in payload.get("entries", []):
            entry = known.get(row.get("value"))
            if not entry:
                continue
            entry.status = row.get("status", entry.status)
            entry.cooldown_until = float(row.get("cooldown_until", entry.cooldown_until))
            entry.last_error = row.get("last_error", entry.last_error)
            entry.used_count = int(row.get("used_count", entry.used_count))


class LLMGateway:
    """OpenAI-compatible gateway with hot-swap key retry preserving full context."""

    def __init__(self, cooldown_seconds: int = 60, retry_attempts: int = 5) -> None:
        self.cooldown_seconds = cooldown_seconds
        self.retry_attempts = retry_attempts
        self.pools: Dict[str, KeyPool] = {}
        self.models: Dict[str, Dict[str, str]] = {}
        self.state_file: Optional[Path] = None

    def register_model(self, model_alias: str, provider: str, model_name: str, base_url: str, keys: List[str]) -> None:
        alias = model_alias.lower()
        self.models[alias] = {"provider": provider, "model_name": model_name, "base_url": base_url.rstrip("/")}
        self.pools[alias] = KeyPool(alias, keys, cooldown_seconds=self.cooldown_seconds)

    def configure_state_file(self, path: str) -> None:
        self.state_file = Path(path)

    def save_state(self) -> None:
        if not self.state_file:
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {alias: pool.dump_state() for alias, pool in self.pools.items()}
        self.state_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def restore_state(self) -> None:
        if not self.state_file or not self.state_file.exists():
            return
        payload = json.loads(self.state_file.read_text(encoding="utf-8"))
        for alias, pool_state in payload.items():
            pool = self.pools.get(alias)
            if pool:
                pool.restore_state(pool_state)
        self.unlock_stale_pools()

    def unlock_stale_pools(self) -> None:
        """Если после restore все ключи в пуле недоступны — сброс (старый state после смены URL/ключа)."""
        for alias, pool in self.pools.items():
            pool._refresh_cooldowns()
            if any(e.status == "active" for e in pool.entries):
                continue
            LOGGER.warning(
                "Пул %s: нет активных ключей в сохранённом state — сброс в active (если снова 401, проверь модель/ключ на шлюзе).",
                alias,
            )
            for e in pool.entries:
                e.status = "active"
                e.cooldown_until = 0.0
                e.last_error = ""

    async def chat(self, model_alias: str, messages: List[dict], temperature: float = 0.4) -> str:
        alias = model_alias.lower()
        if alias not in self.models or alias not in self.pools:
            raise RuntimeError(f"Model alias '{model_alias}' not registered")
        model_cfg = self.models[alias]
        pool = self.pools[alias]
        last_error: Optional[Exception] = None
        max_tries = max(self.retry_attempts, len(pool.entries), 6)
        for attempt in range(max_tries):
            key = await pool.get_key()
            try:
                return await self._openai_chat(
                    base_url=model_cfg["base_url"],
                    api_key=key,
                    model_name=model_cfg["model_name"],
                    messages=messages,
                    temperature=temperature,
                )
            except ProviderError as exc:
                last_error = exc
                await pool.mark_error(key=key, status_code=exc.status_code, body=exc.body)
                if exc.status_code == 429:
                    base = float(os.getenv("GATEWAY_429_SLEEP_SECONDS", "8"))
                    mult = float(os.getenv("GATEWAY_429_SLEEP_BACKOFF", "1.35"))
                    delay = min(90.0, base * (mult ** attempt))
                    await asyncio.sleep(delay)
                elif exc.status_code >= 500:
                    await asyncio.sleep(float(os.getenv("GATEWAY_5XX_SLEEP_SECONDS", "4")))
                continue
            except Exception as exc:  # pylint: disable=broad-except
                last_error = exc
                await asyncio.sleep(min(5.0, 0.35 * (attempt + 1)))
        raise RuntimeError(f"Hot-swap failed for {model_alias}: {last_error}")

    async def _openai_chat(
        self, base_url: str, api_key: str, model_name: str, messages: List[dict], temperature: float
    ) -> str:
        payload = {"model": model_name, "messages": messages, "temperature": temperature}
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        _conn = gateway_aiohttp_connector()
        total = float(os.getenv("GATEWAY_CHAT_TIMEOUT_SECONDS", "90"))
        with gateway_request_lock(api_key):
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=total),
                connector=_conn,
            ) as session:
                async with session.post(f"{base_url}/chat/completions", headers=headers, json=payload) as response:
                    body = await response.text()
                    if response.status >= 400:
                        raise ProviderError(response.status, body)
                    data = json.loads(body)
                    return data["choices"][0]["message"]["content"]


class ProviderError(Exception):
    def __init__(self, status_code: int, body: str) -> None:
        super().__init__(f"{status_code}: {body[:160]}")
        self.status_code = status_code
        self.body = body


def parse_key_list(raw: str) -> List[str]:
    return [x.strip() for x in raw.split(",") if x.strip()]


def load_keys_from_env_or_file(
    env_keys_var: str,
    env_file_var: str,
    *,
    base_dir: Optional[Union[Path, str]] = None,
) -> List[str]:
    """Ключи из ENV (через запятую) или из файла. Относительные пути — от base_dir (корень проекта)."""
    if env_keys_var:
        keys_raw = os.getenv(env_keys_var, "").strip()
        if keys_raw:
            return parse_key_list(keys_raw)
    file_path_raw = os.getenv(env_file_var, "").strip()
    if not file_path_raw:
        return []
    path = Path(file_path_raw)
    if not path.is_absolute() and base_dir:
        path = Path(base_dir).resolve() / path
    if not path.is_file():
        return []
    keys: List[str] = []
    with open(path, "r", encoding="utf-8") as file_obj:
        for line in file_obj:
            line = line.strip()
            if line and not line.startswith("#"):
                keys.append(line)
    return keys
