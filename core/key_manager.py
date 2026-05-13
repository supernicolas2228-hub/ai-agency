from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


LOGGER = logging.getLogger("ai_agency.key_manager")


@dataclass
class ProviderLimits:
    req_per_minute: Optional[int] = None
    req_per_day: Optional[int] = None
    tokens_per_minute: Optional[int] = None
    tokens_per_month: Optional[int] = None
    neurons_per_day: Optional[int] = None


@dataclass
class KeyState:
    key: str
    status: str = "active"
    cooldown_until: float = 0.0
    errors: int = 0
    last_used: float = 0.0
    used_count: int = 0
    exhausted_reason: str = ""


class KeyManager:
    PROVIDER_LIMITS: Dict[str, ProviderLimits] = {
        "openrouter": ProviderLimits(req_per_minute=20, req_per_day=50),
        "google_ai": ProviderLimits(req_per_minute=30, req_per_day=14400),
        "groq": ProviderLimits(req_per_day=14400, tokens_per_minute=12000),
        "cerebras": ProviderLimits(req_per_day=14400, tokens_per_minute=64000),
        "github_models": ProviderLimits(),
        "cloudflare": ProviderLimits(neurons_per_day=10000),
        "mistral": ProviderLimits(tokens_per_minute=500000, tokens_per_month=1_000_000_000),
        "cohere": ProviderLimits(req_per_minute=20, req_per_day=1000),
    }

    def __init__(self, env_file: str = ".env") -> None:
        self.env_file = Path(env_file)
        self.root = self.env_file.resolve().parent
        self.cooldown_seconds = int(os.getenv("KEY_COOLDOWN_SECONDS", "60"))
        self.rotation_mode = os.getenv("KEY_ROTATION_MODE", "auto")
        self.retry_attempts = int(os.getenv("KEY_RETRY_ATTEMPTS", "3"))
        self.state_file = self.root / "logs" / "key_state.json"
        self._lock = asyncio.Lock()
        self._keys: Dict[str, List[KeyState]] = {}
        self._rr_index: Dict[str, int] = {}

        self.agent_fallbacks: Dict[str, List[Tuple[str, str]]] = self._build_fallback_chains()
        self.load_keys()
        self.restore_state()

    def _build_fallback_chains(self) -> Dict[str, List[Tuple[str, str]]]:
        chains: Dict[str, List[Tuple[str, str]]] = {}
        prefixes = ("CODER", "DESIGNER", "MARKETER", "SMART")
        for name in prefixes:
            chain: List[Tuple[str, str]] = []
            values: List[str] = []
            primary = os.getenv(f"{name}_PRIMARY_MODEL") or os.getenv(f"{name}_MODEL")
            if primary:
                values.append(primary)
            for i in range(1, 6):
                val = os.getenv(f"{name}_FALLBACK_{i}")
                if val:
                    values.append(val)
            if not values and name == "SMART":
                fallback = os.getenv("SMART_FALLBACK")
                if fallback:
                    values.append(fallback)

            for item in values:
                provider, model = self._split_provider_model(item)
                chain.append((provider, model))
            chains[name.lower()] = chain
        return chains

    @staticmethod
    def _split_provider_model(value: str) -> Tuple[str, str]:
        if ":" not in value:
            return value.strip().lower(), ""
        provider, model = value.split(":", 1)
        return provider.strip().lower(), model.strip()

    def _provider_key_file_map(self) -> Dict[str, str]:
        return {
            "openrouter": os.getenv("OPENROUTER_KEYS_FILE", "keys/openrouter.txt"),
            "google_ai": os.getenv("GOOGLE_AI_KEYS_FILE", "keys/google_ai_studio.txt"),
            "groq": os.getenv("GROQ_KEYS_FILE", "keys/groq.txt"),
            "cerebras": os.getenv("CEREBRAS_KEYS_FILE", "keys/cerebras.txt"),
            "github_models": os.getenv("GITHUB_MODELS_KEYS_FILE", "keys/github_models.txt"),
            "cloudflare": os.getenv("CLOUDFLARE_KEYS_FILE", "keys/cloudflare.txt"),
            "mistral": os.getenv("MISTRAL_KEYS_FILE", "keys/mistral.txt"),
            "cohere": os.getenv("COHERE_KEYS_FILE", "keys/cohere.txt"),
        }

    def load_keys(self) -> None:
        provider_files = self._provider_key_file_map()
        for provider, rel_path in provider_files.items():
            file_path = self.root / rel_path
            file_path.parent.mkdir(parents=True, exist_ok=True)
            if not file_path.exists():
                file_path.write_text("", encoding="utf-8")

            lines = [
                x.strip()
                for x in file_path.read_text(encoding="utf-8").splitlines()
                if x.strip() and not x.strip().startswith("#")
            ]
            self._keys[provider] = [KeyState(key=l) for l in lines]
            self._rr_index[provider] = 0

    def reload_keys(self) -> None:
        old_by_provider = {p: {s.key: s for s in states} for p, states in self._keys.items()}
        self.load_keys()
        for provider, states in self._keys.items():
            old_map = old_by_provider.get(provider, {})
            for idx, state in enumerate(states):
                prev = old_map.get(state.key)
                if prev:
                    states[idx] = prev

    async def get_active_key(self, provider: str) -> str:
        provider = provider.lower()
        async with self._lock:
            self._refresh_cooldowns(provider)
            states = self._keys.get(provider, [])
            if not states:
                raise RuntimeError(f"No keys loaded for provider '{provider}'")

            start = self._rr_index.get(provider, 0)
            for step in range(len(states)):
                idx = (start + step) % len(states)
                s = states[idx]
                if s.status == "active":
                    s.last_used = time.time()
                    s.used_count += 1
                    self._rr_index[provider] = (idx + 1) % len(states)
                    return s.key

            raise RuntimeError(f"All keys unavailable for provider '{provider}'")

    def mark_key_error(self, key: str, error_code: int, provider: str) -> None:
        provider = provider.lower()
        state = self._find_key_state(provider, key)
        if not state:
            return

        state.errors += 1
        if error_code == 429:
            state.status = "cooling_down"
            state.cooldown_until = time.time() + self.cooldown_seconds
            LOGGER.warning("Key cooldown: provider=%s key=***%s", provider, key[-6:])
            return

        if error_code in (401, 403):
            state.status = "exhausted"
            state.exhausted_reason = f"http_{error_code}"
            LOGGER.error("Key exhausted: provider=%s key=***%s", provider, key[-6:])
            return

        state.status = "rate_limited"

    def _find_key_state(self, provider: str, key: str) -> Optional[KeyState]:
        for s in self._keys.get(provider, []):
            if s.key == key:
                return s
        return None

    def _refresh_cooldowns(self, provider: Optional[str] = None) -> None:
        now = time.time()
        providers = [provider] if provider else list(self._keys.keys())
        for p in providers:
            for s in self._keys.get(p, []):
                if s.status == "cooling_down" and now >= s.cooldown_until:
                    s.status = "active"
                    s.cooldown_until = 0.0

    def get_next_fallback(self, current_provider: str, model_type: str) -> Tuple[str, str]:
        current_provider = current_provider.lower()
        model_chain = self.agent_fallbacks.get(model_type.lower(), [])
        for provider, model in model_chain:
            if provider == current_provider:
                continue
            if self._has_any_available(provider):
                return provider, model
        raise RuntimeError(f"No fallback available for '{model_type}' from '{current_provider}'")

    def _has_any_available(self, provider: str) -> bool:
        self._refresh_cooldowns(provider)
        return any(s.status == "active" for s in self._keys.get(provider, []))

    def get_stats(self) -> Dict[str, dict]:
        self._refresh_cooldowns()
        out: Dict[str, dict] = {}
        for provider, states in self._keys.items():
            counts = {"active": 0, "rate_limited": 0, "cooling_down": 0, "exhausted": 0}
            for s in states:
                counts[s.status] = counts.get(s.status, 0) + 1
            out[provider] = {
                "total": len(states),
                "counts": counts,
                "limits": self.PROVIDER_LIMITS.get(provider).__dict__,
            }
        return out

    def save_state(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            p: [
                {
                    "key": s.key,
                    "status": s.status,
                    "cooldown_until": s.cooldown_until,
                    "errors": s.errors,
                    "last_used": s.last_used,
                    "used_count": s.used_count,
                    "exhausted_reason": s.exhausted_reason,
                }
                for s in states
            ]
            for p, states in self._keys.items()
        }
        self.state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def restore_state(self) -> None:
        if not self.state_file.exists():
            return
        raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        for provider, rows in raw.items():
            current = {s.key: s for s in self._keys.get(provider, [])}
            for row in rows:
                obj = current.get(row.get("key"))
                if not obj:
                    continue
                obj.status = row.get("status", obj.status)
                obj.cooldown_until = float(row.get("cooldown_until", obj.cooldown_until))
                obj.errors = int(row.get("errors", obj.errors))
                obj.last_used = float(row.get("last_used", obj.last_used))
                obj.used_count = int(row.get("used_count", obj.used_count))
                obj.exhausted_reason = row.get("exhausted_reason", obj.exhausted_reason)
