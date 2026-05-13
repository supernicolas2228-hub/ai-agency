from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
from io import BytesIO
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Deque, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters as tg_filters

from core.image_gateway import ImageGateway
from core.stateful_rotation import LLMGateway, load_keys_from_env_or_file


def setup_logging(root: Path, file_suffix: str = "") -> None:
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_name = f"errors{file_suffix}.log" if file_suffix else "errors.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[logging.FileHandler(logs / log_name, encoding="utf-8"), logging.StreamHandler()],
    )


def resolve_controller_token() -> str:
    """Один бот = один TELEGRAM_BOT_TOKEN или TOKEN_<роль> при SWARM_SINGLE_AGENT."""
    direct = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if direct:
        return direct
    role = os.getenv("SWARM_SINGLE_AGENT", "").strip().lower()
    by_role = {
        "gemini": "TOKEN_GEMINI",
        "claude": "TOKEN_CLAUDE",
        "claude_code": "TOKEN_CLAUDE_CODE",
        "gpt": "TOKEN_GPT",
        "media": "TOKEN_MEDIA",
    }
    if role in by_role:
        t = os.getenv(by_role[role], "").strip()
        if t:
            return t
    return os.getenv("TOKEN_GEMINI", "").strip() or os.getenv("TELEGRAM_ORCHESTRATOR_BOT_TOKEN", "").strip()


def resolve_state_suffix() -> str:
    """Отдельные файлы памяти/keypool на каждый PM2-процесс (иначе конфликт)."""
    custom = os.getenv("SWARM_STATE_SUFFIX", "").strip()
    if custom:
        return custom if custom.startswith("_") else f"_{custom}"
    role = os.getenv("SWARM_SINGLE_AGENT", "").strip().lower()
    return f"_{role}" if role else ""


def parse_telegram_group_id(raw: Optional[str]) -> int:
    """
    ID супергруппы в Bot API — отрицательный (часто -100...).
    Если в .env вставили положительное число без минуса — приводим к -abs(n).
    """
    if not raw:
        return 0
    s = str(raw).strip()
    if not s or s == "0":
        return 0
    try:
        n = int(s)
    except ValueError:
        return 0
    if n == 0:
        return 0
    if n < 0:
        return n
    return -abs(n)


def env_swarm_group_bot_usernames() -> set[str]:
    """Username ботов офиса без @ — для «в группе отвечают только упомянутые» (см. SWARM_GROUP_BOT_USERNAMES)."""
    raw = os.getenv("SWARM_GROUP_BOT_USERNAMES", "").strip()
    if not raw:
        return set()
    return {p.strip().lstrip("@").lower() for p in raw.split(",") if p.strip()}


def mention_usernames_from_message(message) -> set[str]:
    """@username из entities (надёжнее подстроки в тексте)."""
    if not message or not message.text or not message.entities:
        return set()
    out: set[str] = set()
    text = message.text
    for ent in message.entities:
        raw_t = getattr(ent, "type", None)
        if raw_t is None:
            continue
        if hasattr(raw_t, "name"):
            ename = str(raw_t.name).lower()
        elif hasattr(raw_t, "value"):
            ename = str(raw_t.value).lower()
        else:
            ename = str(raw_t).lower()
        if ename == "mention":
            slug = text[ent.offset : ent.offset + ent.length].lstrip("@").lower()
            if slug:
                out.add(slug)
        elif ename == "text_mention":
            u = getattr(ent, "user", None)
            if u and getattr(u, "username", None):
                out.add(u.username.lower())
    return out


@dataclass
class AgentProfile:
    name: str
    display_name: str
    trigger_words: Tuple[str, ...]
    system_prompt: str
    fast_alias: str
    pro_alias: Optional[str] = None
    lite_alias: Optional[str] = None
    mode: str = "pro"


class SharedMemory:
    def __init__(self, max_messages: int = 80, memory_file: Optional[Path] = None) -> None:
        self._mem: Dict[int, Deque[dict]] = defaultdict(lambda: deque(maxlen=max_messages))
        self.memory_file = memory_file
        self.max_messages = max_messages
        self.load()

    def add(self, chat_id: int, role: str, content: str, speaker: str) -> None:
        self._mem[chat_id].append({"role": role, "content": f"[{speaker}] {content}"[:8000]})
        self.save()

    def get(self, chat_id: int) -> List[dict]:
        return list(self._mem[chat_id])

    def save(self) -> None:
        if not self.memory_file:
            return
        payload = {str(chat_id): list(items) for chat_id, items in self._mem.items()}
        self.memory_file.parent.mkdir(parents=True, exist_ok=True)
        self.memory_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def load(self) -> None:
        if not self.memory_file or not self.memory_file.exists():
            return
        payload = json.loads(self.memory_file.read_text(encoding="utf-8"))
        for chat_id, items in payload.items():
            dq: Deque[dict] = deque(maxlen=self.max_messages)
            for item in items:
                dq.append(item)
            self._mem[int(chat_id)] = dq


@dataclass
class SwarmSettings:
    group_id: int
    image_keywords: Tuple[str, ...] = ("картинку", "изображение", "image", "animation", "анимацию", "видео")
    video_keywords: Tuple[str, ...] = ("видео", "анимац", "video", "animation", "veo")
    hard_keywords: Tuple[str, ...] = ("сложн", "production", "прод", "архитект", "масштаб", "мультиагент")


def _read_key_lines(path: Path) -> List[str]:
    """Одна строка — один API-ключ; # и пустые строки пропускаются."""
    if not path.is_file():
        return []
    keys: List[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            keys.append(line)
    return keys


class SwarmOrchestrator:
    def __init__(self, env_file: str = ".env") -> None:
        # Роль задаёт ecosystem / PM2. Общий .env и файл бота могут содержать свой SWARM_SINGLE_AGENT —
        # иначе два бота путаются и «Клауд» показывает ошибку «GPT» и наоборот.
        _pm2_agent = os.environ.get("SWARM_SINGLE_AGENT", "").strip().lower()
        bot_rel = Path(env_file).expanduser()
        bot_path = bot_rel.resolve() if bot_rel.is_absolute() else (Path.cwd() / bot_rel).resolve()
        self.root = bot_path.parent
        shared_env = self.root / ".env"
        if shared_env.is_file():
            load_dotenv(shared_env, override=False)
        load_dotenv(bot_path, override=True)
        if _pm2_agent:
            os.environ["SWARM_SINGLE_AGENT"] = _pm2_agent
        self.single_agent_mode = os.getenv("SWARM_SINGLE_AGENT", "").strip().lower()
        self._apply_shared_api_keys_from_env()
        self.state_suffix = resolve_state_suffix()
        setup_logging(self.root, file_suffix=self.state_suffix)
        self.logger = logging.getLogger("ai_agency.swarm")
        self.memory = SharedMemory(
            max_messages=int(os.getenv("SWARM_MEMORY_SIZE", "120")),
            memory_file=self.root / "logs" / f"swarm_memory{self.state_suffix}.json",
        )
        self.office_brief = self._load_office_brief()
        self._chat_context: Dict[int, str] = {}
        self.gateway = LLMGateway(
            cooldown_seconds=int(os.getenv("KEY_COOLDOWN_SECONDS", "60")),
            retry_attempts=int(os.getenv("KEY_RETRY_ATTEMPTS", "5")),
        )
        img_keys_raw = os.getenv("IMAGE_KEYS", "").strip()
        if not img_keys_raw:
            img_keys_raw = os.getenv("STA_MASTER_KEY", "").strip()
        vid_keys_raw = os.getenv("VIDEO_KEYS", "").strip()
        if not vid_keys_raw:
            vid_keys_raw = os.getenv("STA_MASTER_KEY", "").strip()
        self.image_gateway = ImageGateway(
            provider=os.getenv("IMAGE_PROVIDER", "nano_banana_2"),
            model=os.getenv("IMAGE_MODEL", "nano-banana-2"),
            base_url=os.getenv("IMAGE_BASE_URL", "https://api.freetheai.xyz/v1"),
            keys_raw=img_keys_raw,
            cooldown_seconds=int(os.getenv("KEY_COOLDOWN_SECONDS", "60")),
            retry_attempts=int(os.getenv("KEY_RETRY_ATTEMPTS", "5")),
        )
        self.video_gateway = ImageGateway(
            provider=os.getenv("VIDEO_PROVIDER", "veo_3_1"),
            model=os.getenv("VIDEO_MODEL", "veo-3.1"),
            base_url=os.getenv("VIDEO_BASE_URL", "https://api.freetheai.xyz/v1"),
            keys_raw=vid_keys_raw,
            cooldown_seconds=int(os.getenv("KEY_COOLDOWN_SECONDS", "60")),
            retry_attempts=int(os.getenv("KEY_RETRY_ATTEMPTS", "5")),
        )
        self.external_text_fallback_enabled = os.getenv("EXTERNAL_TEXT_FALLBACK_ENABLED", "false").lower() == "true"
        self.gateway.configure_state_file(str(self.root / "logs" / f"keypool_state{self.state_suffix}.json"))
        _gid_raw = os.getenv("TELEGRAM_GROUP_ID", "0")
        _gid = parse_telegram_group_id(_gid_raw)
        self.settings = SwarmSettings(group_id=_gid)
        self.controller_token = resolve_controller_token()
        self.agent_profiles: Dict[str, AgentProfile] = {}
        self.app: Optional[Application] = None
        self._register_models()
        self.gateway.restore_state()
        self._register_agents()
        self.logger.info("Процесс: SWARM_SINGLE_AGENT=%s env_file=%s", self.single_agent_mode, env_file)
        if _gid_raw and str(_gid_raw).strip() not in ("", "0"):
            self.logger.info("TELEGRAM_GROUP_ID=%s (фильтр группы активен; 0 = все чаты)", _gid)
            try:
                if int(str(_gid_raw).strip()) > 0 and _gid < 0:
                    self.logger.info("ID был положительным — используется формат Bot API: %s", _gid)
            except ValueError:
                pass

    def _apply_shared_api_keys_from_env(self) -> None:
        """
        Один шлюз (API_BASE_URL). STA_MASTER_KEY — общий пул; в каждый KEYS_* подставляется только если переменная ещё пустая,
        чтобы .env.bot.* мог задать свой STA на процесс (разные ключи = нет общей concurrency на одном sta у всех ботов сразу).
        """
        default_gw = "https://api.freetheai.xyz/v1"
        api_base = (
            os.getenv("API_BASE_URL", "").strip().rstrip("/")
            or os.getenv("BASE_URL", "").strip().strip('"').strip("'").rstrip("/")
        )
        if not api_base:
            api_base = default_gw
        os.environ["API_BASE_URL"] = api_base
        for var in (
            "GEMINI_BASE_URL",
            "CLAUDE_BASE_URL",
            "CLAUDE_CODE_BASE_URL",
            "GPT_BASE_URL",
            "IMAGE_BASE_URL",
            "VIDEO_BASE_URL",
            "OPENROUTER_BASE_URL",
        ):
            os.environ[var] = api_base

        universal = (
            os.getenv("STA_MASTER_KEY", "").strip()
            or os.getenv("FREETEST_API_KEY", "").strip()
            or os.getenv("STA_UNIVERSAL_KEY", "").strip()
        )
        if not universal:
            cand = (os.getenv("KEYS_OPENROUTER", "").strip() or os.getenv("KEYS_GEMINI", "").strip())
            if cand:
                universal = cand.split(",")[0].strip()

        if universal:
            os.environ["STA_MASTER_KEY"] = universal
            os.environ["FREETEST_API_KEY"] = universal
            for var in (
                "KEYS_OPENROUTER",
                "OPENROUTER_KEYS",
                "KEYS_GEMINI",
                "DESIGN_KEYS",
                "CONTENT_KEYS",
                "DEV_KEYS",
                "KEYS_CLAUDE",
                "KEYS_CLAUDE_CODE",
                "KEYS_GPT",
                "ANTHROPIC_API_KEY",
                "OPENAI_API_KEY",
                "IMAGE_KEYS",
                "VIDEO_KEYS",
            ):
                if not os.getenv(var, "").strip():
                    os.environ[var] = universal
            return

        shared_or = os.getenv("KEYS_OPENROUTER", "").strip() or os.getenv("OPENROUTER_KEYS", "").strip()
        if shared_or:
            for var in (
                "KEYS_CLAUDE",
                "CONTENT_KEYS",
                "KEYS_CLAUDE_CODE",
                "DEV_KEYS",
                "KEYS_GPT",
            ):
                if not os.getenv(var, "").strip():
                    os.environ[var] = shared_or

        gem = (
            os.getenv("KEYS_GEMINI", "").strip()
            or os.getenv("GEMINI_API_KEY", "").strip()
            or os.getenv("GOOGLE_AI_API_KEY", "").strip()
        )
        if gem and not os.getenv("KEYS_GEMINI", "").strip():
            os.environ["KEYS_GEMINI"] = gem

        sta = os.getenv("STA_MASTER_KEY", "").strip() or os.getenv("FREETEST_API_KEY", "").strip()
        if sta:
            if not os.getenv("IMAGE_KEYS", "").strip():
                os.environ["IMAGE_KEYS"] = sta
            if not os.getenv("VIDEO_KEYS", "").strip():
                os.environ["VIDEO_KEYS"] = sta

    def _should_register_llm(self, agent_name: str) -> bool:
        if self.single_agent_mode == "media":
            return False
        if not self.single_agent_mode:
            return True
        return self.single_agent_mode == agent_name

    def _register_models(self) -> None:
        if self.single_agent_mode == "media":
            return
        gw = os.getenv("API_BASE_URL", "https://api.freetheai.xyz/v1").strip().rstrip("/")
        if self._should_register_llm("gemini"):
            self._register_agent_models(
                agent_name="gemini",
                keys_vars=("KEYS_GEMINI", "DESIGN_KEYS"),
                file_var="DESIGN_KEYS_FILE",
                fast_model_var="MODEL_GEMINI_FAST",
                fast_default="gemini-2.0-flash",
                pro_model_var="MODEL_GEMINI_PRO",
                pro_default="gemini-2.5-pro",
                base_url_var="GEMINI_BASE_URL",
                base_url_default=gw,
                provider="openai",
            )
        if self._should_register_llm("claude"):
            self._register_agent_models(
                agent_name="claude",
                keys_vars=("KEYS_CLAUDE", "CONTENT_KEYS"),
                file_var="CONTENT_KEYS_FILE",
                fast_model_var="MODEL_CLAUDE_FAST",
                fast_default="anthropic/claude-3.5-sonnet",
                pro_model_var="MODEL_CLAUDE_PRO",
                pro_default="anthropic/claude-3.7-sonnet",
                base_url_var="CLAUDE_BASE_URL",
                base_url_default=gw,
                provider="openai",
                lite_model_var="MODEL_CLAUDE_LITE",
                lite_default="cat/claude-4-5-haiku",
            )
        if self._should_register_llm("claude_code"):
            self._register_agent_models(
                agent_name="claude_code",
                keys_vars=("KEYS_CLAUDE_CODE", "DEV_KEYS"),
                file_var="DEV_KEYS_FILE",
                fast_model_var="MODEL_CLAUDE_CODE_FAST",
                fast_default="anthropic/claude-3.5-sonnet",
                pro_model_var="MODEL_CLAUDE_CODE_PRO",
                pro_default="anthropic/claude-3.7-sonnet",
                base_url_var="CLAUDE_CODE_BASE_URL",
                base_url_default=gw,
                provider="openai",
                lite_model_var="MODEL_CLAUDE_CODE_LITE",
                lite_default="cat/claude-4-5-haiku",
            )
        if self._should_register_llm("gpt"):
            self._register_agent_models(
                agent_name="gpt",
                keys_vars=("KEYS_GPT", "KEYS_GPT"),
                file_var="GPT_KEYS_FILE",
                fast_model_var="MODEL_GPT_FAST",
                fast_default="gpt-4o-mini",
                pro_model_var="MODEL_GPT_PRO",
                pro_default="gpt-4o",
                base_url_var="GPT_BASE_URL",
                base_url_default=gw,
                provider="openai",
                lite_model_var="MODEL_GPT_LITE",
                lite_default="cat/gpt-5.4",
            )

    def _register_agent_models(
        self,
        agent_name: str,
        keys_vars: Tuple[str, str],
        file_var: str,
        fast_model_var: str,
        fast_default: str,
        pro_model_var: str,
        pro_default: str,
        base_url_var: str,
        base_url_default: str,
        provider: str,
        lite_model_var: Optional[str] = None,
        lite_default: Optional[str] = None,
    ) -> None:
        keys = load_keys_from_env_or_file(keys_vars[0], file_var, base_dir=self.root) or load_keys_from_env_or_file(
            keys_vars[1], file_var, base_dir=self.root
        )
        if not keys:
            keys = self._load_keys_from_fallback_paths(agent_name)
        if not keys:
            self.logger.warning(
                "Ключей нет для %s: проверь %s или *.txt в keys/ (общий .env подхватывается автоматически).",
                agent_name,
                keys_vars[0],
            )
            return
        base_url = os.getenv(base_url_var, base_url_default)
        fast_alias = f"{agent_name}_fast"
        pro_alias = f"{agent_name}_pro"
        self.gateway.register_model(
            model_alias=fast_alias,
            provider=provider,
            model_name=os.getenv(fast_model_var, fast_default),
            base_url=base_url,
            keys=keys,
        )
        self.gateway.register_model(
            model_alias=pro_alias,
            provider=provider,
            model_name=os.getenv(pro_model_var, pro_default),
            base_url=base_url,
            keys=keys,
        )
        if lite_model_var:
            lite_name = os.getenv(lite_model_var, lite_default or "").strip()
            if lite_name:
                lite_alias = f"{agent_name}_lite"
                self.gateway.register_model(
                    model_alias=lite_alias,
                    provider=provider,
                    model_name=lite_name,
                    base_url=base_url,
                    keys=keys,
                )

    def _load_keys_from_fallback_paths(self, agent_name: str) -> List[str]:
        """Если ключи не в .env бота, пробуем общие файлы keys/ (legacy-раскладка)."""
        sub = agent_name.lower()
        if sub in {"claude", "claude_code", "gpt"}:
            orb = os.getenv("OPENROUTER_KEYS_FILE", "").strip()
            if orb:
                orb_path = Path(orb)
                if not orb_path.is_absolute():
                    orb_path = self.root / orb_path
                got = _read_key_lines(orb_path)
                if got:
                    self.logger.info("Ключи для %s из OPENROUTER_KEYS_FILE (%d шт.)", agent_name, len(got))
                    return got
        pairs: Dict[str, Tuple[str, ...]] = {
            "gemini": ("keys/google_ai_studio.txt", "keys/gemini.txt"),
            "gpt": ("keys/gpt.txt", "keys/openrouter.txt"),
            "claude": ("keys/claude.txt", "keys/openrouter.txt"),
            "claude_code": ("keys/claude_code.txt", "keys/dev.txt", "keys/openrouter.txt"),
        }
        for rel in pairs.get(sub, ()):
            got = _read_key_lines(self.root / rel)
            if got:
                self.logger.info("Ключи для %s загружены из %s (%d шт.)", agent_name, rel, len(got))
                return got
        return []

    def _env_key_var_for_role(self) -> str:
        mapping = {
            "gemini": "KEYS_GEMINI",
            "claude": "KEYS_CLAUDE",
            "claude_code": "KEYS_CLAUDE_CODE",
            "gpt": "KEYS_GPT",
            "media": "IMAGE_KEYS / STA_MASTER_KEY",
        }
        return mapping.get(self.single_agent_mode, "KEYS_*")

    def _load_office_brief(self) -> str:
        brief_path = self.root / "office_brief.md"
        if not brief_path.is_file():
            return ""
        text = brief_path.read_text(encoding="utf-8").strip()
        return text[:12000]

    def _load_office_secrets_block(self) -> str:
        """Локальная шпаргалка с секретами (SSH, хостинг, n8n). Не логировать содержимое."""
        path = self.root / "office_secrets.md"
        if not path.is_file():
            return ""
        try:
            return path.read_text(encoding="utf-8").strip()[:16000]
        except OSError:
            return ""

    def _pause_state_path(self) -> Path:
        return self.root / "logs" / "swarm_paused_chats.json"

    def _pause_lock_path(self) -> Path:
        return self.root / "logs" / "swarm_paused_chats.lock"

    def _read_paused_chats_map(self) -> Dict[int, bool]:
        path = self._pause_state_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return {int(k): bool(v) for k, v in data.items()}
        except (json.JSONDecodeError, OSError, ValueError):
            return {}

    def _write_paused_chats_map(self, m: Dict[int, bool]) -> None:
        path = self._pause_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({str(k): v for k, v in sorted(m.items())}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _chat_is_paused(self, chat_id: int) -> bool:
        return self._read_paused_chats_map().get(chat_id, False)

    def _set_chat_paused(self, chat_id: int, paused: bool) -> None:
        try:
            import fcntl  # type: ignore
        except ImportError:  # Windows / без flock
            m = self._read_paused_chats_map()
            if paused:
                m[chat_id] = True
            else:
                m.pop(chat_id, None)
            self._write_paused_chats_map(m)
            return
        lock_p = self._pause_lock_path()
        lock_p.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_p, "w", encoding="utf-8") as lock_f:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
            try:
                m = self._read_paused_chats_map()
                if paused:
                    m[chat_id] = True
                else:
                    m.pop(chat_id, None)
                self._write_paused_chats_map(m)
            finally:
                fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _text_is_pause_command(text: str) -> bool:
        raw = text.strip().lower()
        if not raw or len(raw) > 64:
            return False
        words = raw.split()
        if len(words) > 6:
            return False
        exact = {
            "стоп",
            "stop",
            "хватит",
            "замолчи",
            "молчи",
            "pause",
            "тишина",
            "достаточно",
            "enough",
            "quiet",
            "silence",
            "остановись",
            "остановитесь",
            "заткнись",
            "замолкни",
        }
        if raw in exact:
            return True
        if raw.startswith("не отвечай") and len(words) <= 5:
            return True
        if raw.startswith("не отвечайте") and len(words) <= 5:
            return True
        first = words[0]
        starters = {
            "стоп",
            "stop",
            "хватит",
            "замолчи",
            "молчи",
            "pause",
            "заткнись",
            "тишина",
            "достаточно",
            "enough",
            "остановись",
            "shut",
        }
        if first in starters and len(words) <= 3:
            return True
        if first == "shut" and len(words) >= 2 and words[1] == "up":
            return True
        return False

    @staticmethod
    def _text_is_resume_command(text: str) -> bool:
        raw = text.strip().lower()
        if not raw or len(raw) > 64:
            return False
        words = raw.split()
        if len(words) > 6:
            return False
        exact = {
            "продолжай",
            "продолжить",
            "resume",
            "unpause",
            "включись",
            "включитесь",
            "продолжаем",
        }
        if raw in exact:
            return True
        if raw.startswith("продолжаем работу") and len(words) <= 5:
            return True
        first = words[0]
        if first in {"продолжай", "продолжить", "resume", "unpause", "включись"} and len(words) <= 4:
            return True
        if raw == "go on":
            return True
        return False

    async def _refresh_chat_context(self, chat_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
        parts: List[str] = []
        if self.office_brief:
            parts.append(f"Шпаргалка ИИ-офиса:\n{self.office_brief}")
        secrets = self._load_office_secrets_block()
        if secrets:
            parts.append(
                "Конфиденциальная шпаргалка офиса (хостинг, SSH, n8n, внутренние URL). "
                "Не выводи пароли и ключи в ответах, если владелец явно не просит их процитировать.\n\n"
                + secrets
            )
        try:
            chat = await context.bot.get_chat(chat_id)
            description = (getattr(chat, "description", "") or "").strip()
            if description:
                parts.append(f"Описание Telegram-группы:\n{description[:4000]}")
        except Exception as exc:  # pylint: disable=broad-except
            self.logger.debug("Не удалось прочитать описание группы: %s", exc)
        self._chat_context[chat_id] = "\n\n".join(parts)

    @staticmethod
    def _strip_bot_mention(text: str, bot_username: str) -> str:
        if not bot_username:
            return text.strip()
        return re.sub(rf"@{re.escape(bot_username)}\b", "", text, flags=re.IGNORECASE).strip()

    @staticmethod
    def _clean_agent_output(agent_display_name: str, content: str) -> str:
        cleaned = content.strip()
        prefixes = (
            f"{agent_display_name}:",
            f"{agent_display_name}]",
            f"[{agent_display_name}]",
            f"{agent_display_name}：",
        )
        for _ in range(3):
            before = cleaned
            for prefix in prefixes:
                if cleaned.lower().startswith(prefix.lower()):
                    cleaned = cleaned[len(prefix):].lstrip(" \n:-—]")
            if cleaned == before:
                break
        return cleaned.strip()

    def _register_agents(self) -> None:
        profiles: Dict[str, AgentProfile] = {}
        if "gemini_fast" in self.gateway.models:
            profiles["gemini"] = AgentProfile(
                name="gemini",
                display_name="Gemini SMM",
                trigger_words=(
                    "gemini",
                    "джимини",
                    "джеминай",
                    "гемини",
                    "смм",
                    "smm",
                    "соцсет",
                    "инста",
                    "instagram",
                    "рилс",
                    "reels",
                    "сторис",
                    "stories",
                    "пост",
                    "посты",
                    "контент-план",
                    "контент план",
                    "охват",
                    "вовлеч",
                    "лента",
                    "телеграм канал",
                    "youtube шортс",
                    "карусел",
                    "анимац",
                    "дизайн",
                    "ui",
                    "ux",
                    "референс",
                ),
                system_prompt=(
                    "Ты Gemini в роли SMM (команда А вместе с Claude Code): соцсети, контент-план, посты и рилсы/сторис, "
                    "визуальная подача под площадки, tone of voice ленты. Сайт и UI — когда это часть воронки из соцсетей. "
                    "Не дублируй зону коллеги Claude бизнес-SMM: он про офферы, воронки и упаковку под деньги; ты — про ленту. "
                    "При двух проектах в чате подписывай, о каком треке речь, если неочевидно. Из ТЗ отвечай только за свою зону."
                ),
                fast_alias="gemini_fast",
                pro_alias="gemini_pro",
            )
        if "claude_code_fast" in self.gateway.models:
            profiles["claude_code"] = AgentProfile(
                name="claude_code",
                display_name="Claude Code",
                trigger_words=(
                    "claude code",
                    "клод код",
                    "код",
                    "сайт",
                    "лендинг",
                    "деплой",
                    "баг",
                    "сервер",
                    "vps",
                    "git",
                    "тз",
                    "техническое задание",
                    "проект",
                    "заказчик",
                ),
                system_prompt=(
                    "Ты Claude Code (команда А с Gemini SMM): технический лид по коду, архитектуре и деплою. "
                    "Формулировки «что строим» согласуй с ТЗ и с коллегами; при двух проектах явно указывай трек. "
                    "Проектируешь и пишешь код, шаги деплоя, риски. Не расписывай бизнес-стратегию за Claude бизнес-SMM."
                ),
                fast_alias="claude_code_fast",
                pro_alias="claude_code_pro",
                lite_alias="claude_code_lite" if "claude_code_lite" in self.gateway.models else None,
            )
        if "claude_fast" in self.gateway.models:
            profiles["claude"] = AgentProfile(
                name="claude",
                display_name="Claude бизнес-SMM",
                trigger_words=(
                    "claude",
                    "клод",
                    "бизнес-смм",
                    "бизнес смм",
                    "упаковк",
                    "ltv",
                    "лид",
                    "лиды",
                    "конверс",
                    "воронк",
                    "оффер",
                    "офер",
                    "утп",
                    "b2b",
                    "b2c",
                    "текст",
                    "маркетинг",
                    "seo",
                    "продажи",
                    "контент",
                    "копирайт",
                    "реклам",
                    "аналитик",
                    "рынок",
                    "исслед",
                    "источник",
                    "факт",
                    "новости",
                    "поиск",
                    "perplexity",
                    "перплексити",
                ),
                system_prompt=(
                    "Ты Claude в роли бизнес-SMM и смыслового анализа (команда Б с Cursor): офферы, УТП, воронки, продающие тексты, "
                    "упаковка под лиды; плюс кратко — фактоидно и по делу о рынке, трендах и формулировках, без выдуманных ссылок. "
                    "Отдельного бота Perplexity нет — эту часть берёшь ты там, где нужен «поиск смысла», не раздувая ответ. "
                    "Не дублируй ленту и контент-план за Gemini. При двух проектах обозначай трек. Из ТЗ — только своя зона."
                ),
                fast_alias="claude_fast",
                pro_alias="claude_pro",
                lite_alias="claude_lite" if "claude_lite" in self.gateway.models else None,
            )
        if "gpt_fast" in self.gateway.models:
            profiles["gpt"] = AgentProfile(
                name="gpt",
                display_name="Cursor",
                trigger_words=(
                    "ревью",
                    "review",
                    "архитект",
                    "второе мнение",
                    "gpt",
                    "cursor",
                    "курсор",
                    "риски",
                    "аудит",
                    "план кода",
                ),
                system_prompt=(
                    "Ты Cursor (команда Б с Claude бизнес-SMM): второе мнение — архитектура, ревью, риски, проверка логики. "
                    "Коротко и прицельно. При пересечении с командой А (код/смм) не спорь лишним текстом — укажи несостыковку одной фразой."
                ),
                fast_alias="gpt_fast",
                pro_alias="gpt_pro",
                lite_alias="gpt_lite" if "gpt_lite" in self.gateway.models else None,
            )
        self.agent_profiles = profiles

    def _public_llm_label_for_errors(self) -> str:
        """
        Человекочитаемое имя для сообщений про лимиты/ошибки.
        Раньше везде писало «Gemini», из‑за этого в боте Kimi пользователи видели неверного агента.
        """
        mode = self.single_agent_mode
        if mode and mode in self.agent_profiles:
            return self.agent_profiles[mode].display_name
        if mode:
            preset = {
                "gemini": "Gemini SMM",
                "claude": "Claude бизнес-SMM",
                "claude_code": "Claude Code",
                "gpt": "Cursor",
            }
            return preset.get(mode, mode.replace("_", " ").title())
        if len(self.agent_profiles) == 1:
            return next(iter(self.agent_profiles.values())).display_name
        if self.agent_profiles:
            return ", ".join(sorted({p.display_name for p in self.agent_profiles.values()}))
        return "LLM"

    def _alias_fallback_chain(self, profile: AgentProfile) -> List[str]:
        """
        Порядок попыток шлюза.
        pro / auto: сначала pro (лучше качество), при сбое/лимитах → fast → lite (если есть).
        mode=fast: только fast, потом lite.
        """
        if profile.mode == "fast":
            chain = [profile.fast_alias]
            if profile.lite_alias and profile.lite_alias not in chain:
                chain.append(profile.lite_alias)
            return chain
        chain: List[str] = []
        if profile.pro_alias:
            chain.append(profile.pro_alias)
        chain.append(profile.fast_alias)
        if profile.lite_alias and profile.lite_alias not in chain:
            chain.append(profile.lite_alias)
        deduped: List[str] = []
        for a in chain:
            if not deduped or deduped[-1] != a:
                deduped.append(a)
        return deduped

    async def _gateway_chat_cascade(
        self, profile: AgentProfile, messages: List[dict], temperature: float = 0.35
    ) -> str:
        chain = self._alias_fallback_chain(profile)
        last_exc: Optional[Exception] = None
        for alias in chain:
            try:
                return await self.gateway.chat(alias, messages, temperature=temperature)
            except Exception as exc:  # pylint: disable=broad-except
                last_exc = exc
                self.logger.info(
                    "%s: модель %s недоступна (%s), пробую следующую лёгкую",
                    profile.display_name,
                    alias,
                    exc,
                )
                continue
        if last_exc:
            raise last_exc
        raise RuntimeError(f"Нет алиасов для {profile.name}")

    async def generate_agent_reply(self, profile: AgentProfile, chat_id: int, user_text: str) -> str:
        chat_memory = self.memory.get(chat_id)
        system_prompt = profile.system_prompt
        office_context = self._chat_context.get(chat_id, "")
        if office_context:
            system_prompt += (
                "\n\nВсегда учитывай постоянный контекст офиса ниже. Не нарушай ТЗ клиента; "
                "креатив предлагай только как вариант, если он не противоречит задаче.\n\n"
                f"{office_context}"
            )
        system_prompt += (
            "\n\nПро идентичность и «какая модель»: ты — «"
            f"{profile.display_name}» в ИИ-офисе TrueWebWork; запросы к нейросети идут через корпоративный шлюз STA "
            "(freetheai), не через личный OpenRouter пользователя. OmniRoute не подключён. На вопросы о точном названии "
            "веса отвечай кратко своей ролью из чата; не направляй смотреть OmniRoute или кабинет OpenRouter."
            "\n\n**Язык:** отвечай **всегда только на русском**, даже если запрос на английском или другом языке "
            "(код, имена собственные, цитаты можно оставить как есть)."
            "\n\n**Объём:** по умолчанию **кратко**, без воды. На пустые приветствия — 1–3 коротких предложения. "
            "Развёрнуто — только при явном ТЗ или запросе деталей. Из сообщения выделяй **только свою зону**; один уточняющий вопрос лучше, чем длинный общий текст."
        )
        messages = [{"role": "system", "content": system_prompt}] + chat_memory + [
            {"role": "user", "content": user_text}
        ]
        output = await self._gateway_chat_cascade(profile, messages, temperature=0.35)
        return self._clean_agent_output(profile.display_name, output)

    def _looks_like_project_brief(self, text: str) -> bool:
        low = text.lower()
        direct = ("тз", "техническое задание", "бриф", "заказчик", "клиент прислал", "нужно сделать сайт")
        project_words = ("сайт", "лендинг", "бот", "автоматизац", "n8n", "мессенджер", "соцсет")
        action_words = ("сделать", "разработать", "создать", "собрать", "реализовать")
        return any(x in low for x in direct) or (any(x in low for x in project_words) and any(x in low for x in action_words))

    async def run_team_project_workflow(self, chat_id: int, user_text: str) -> str:
        if "claude_code" not in self.agent_profiles:
            raise RuntimeError("Командный workflow доступен в процессе Claude Code.")
        lead = self.agent_profiles["claude_code"]
        office_context = self._chat_context.get(chat_id, "")
        base_context = (
            "Ты помогаешь собрать ответы ИИ-офиса TrueWebWork. Две команды: А — Gemini SMM + Claude Code (контент-лон и разработка); "
            "Б — Claude бизнес-SMM + Cursor (упаковка, факты/смысл, ревью). Отдельного координатор-бота нет — каждый голос даёт свою зону. "
            "Клиентское ТЗ нельзя самовольно менять. Если ТЗ неполное — кратко вопросы и допущения, плюс рабочий MVP. "
            "Все формулировки только на русском."
        )
        if office_context:
            base_context += f"\n\nПостоянный контекст офиса:\n{office_context}"

        role_steps = [
            (
                "Gemini SMM / команда А",
                "Контент-план, лента, посты/рилсы, визуал — только твоя зона. Кратко.",
            ),
            (
                "Claude бизнес-SMM + смысловой поиск / команда Б",
                "Оффер, воронка, упаковка; по делу — факты и ориентиры по теме без воды. Кратко.",
            ),
            (
                "Claude Code / команда А",
                "Стек, компоненты, данные, анимации, интеграции, порядок работ. Кратко.",
            ),
            (
                "Cursor / команда Б",
                "Риски, несостыковки, что уточнить у клиента и что делать сразу. Очень кратко.",
            ),
        ]
        notes: List[str] = []
        for role, instruction in role_steps:
            messages = [
                {"role": "system", "content": f"{base_context}\n\nСейчас ты роль: {role}."},
                {"role": "user", "content": f"ТЗ/задача клиента:\n{user_text}\n\n{instruction}"},
            ]
            out = await self._gateway_chat_cascade(lead, messages, temperature=0.35)
            notes.append(f"### {role}\n{out.strip()}")

        final_messages = [
            {"role": "system", "content": base_context},
            {
                "role": "user",
                "content": (
                    "Ниже мнения ролей ИИ-офиса. Склей в единый результат для владельца проекта: план, дизайн-направление, "
                    "тексты, анимации, технический план, первые шаги. При противоречиях — согласуй команды А и Б с ТЗ, без дубляжа. "
                    "Только русский, без воды.\n\n"
                    + "\n\n".join(notes)
                ),
            },
        ]
        final = await self._gateway_chat_cascade(lead, final_messages, temperature=0.25)
        return self._clean_agent_output("Claude Code", final)

    async def dispatch(self, chat_id: int, user_text: str) -> List[Tuple[str, str]]:
        text = user_text.lower()
        selected: List[AgentProfile] = []
        for profile in self.agent_profiles.values():
            if any(word in text for word in profile.trigger_words):
                selected.append(profile)
        if not selected:
            if self.single_agent_mode and self.single_agent_mode in self.agent_profiles:
                selected = [self.agent_profiles[self.single_agent_mode]]
            else:
                selected = list(self.agent_profiles.values())
                # Один процесс со всеми ролями: сначала команда А (контент), затем Б и разработка.
                _order = {"gemini": 0, "claude": 1, "claude_code": 2, "gpt": 3}
                selected.sort(key=lambda p: _order.get(p.name, 99))

        replies: List[Tuple[str, str]] = []
        for profile in selected:
            output = await self.generate_agent_reply(profile, chat_id, user_text)
            replies.append((profile.name, output))
            self.memory.add(chat_id, "assistant", output, profile.display_name)

            if self.single_agent_mode:
                continue
            low = output.lower()
            delegation_map = {
                "@claude_code": "claude_code",
                "@gemini": "gemini",
                "@claude": "claude",
                "@gpt": "gpt",
                "@cursor": "gpt",
            }
            for marker, target in delegation_map.items():
                if marker not in low or profile.name == target or target not in self.agent_profiles:
                    continue
                extra = await self.generate_agent_reply(
                    self.agent_profiles[target], chat_id, f"Коллега просит: {output}"
                )
                replies.append((target, extra))
                self.memory.add(chat_id, "assistant", extra, self.agent_profiles[target].display_name)
        return replies

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        stats = {name: pool.stats() for name, pool in self.gateway.pools.items()}
        agent_modes = {name: profile.mode for name, profile in self.agent_profiles.items()}
        await update.message.reply_text(f"Pools: {stats}\nModes: {agent_modes}")

    async def cmd_agents(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        lines = [
            f"{p.display_name}: mode={p.mode}, fast={p.fast_alias}, pro={p.pro_alias or '-'}, lite={p.lite_alias or '-'}"
            for p in self.agent_profiles.values()
        ]
        await update.message.reply_text("\n".join(lines) if lines else "Агенты не зарегистрированы")

    async def cmd_mode(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        args = context.args
        if len(args) != 2:
            names = "|".join(sorted(self.agent_profiles.keys())) if self.agent_profiles else "agent"
            await update.message.reply_text(
                f"Использование: /mode <{names}> <auto|fast|pro>\n"
                "pro|auto — сначала лучшая модель (pro), при ошибке легче (fast, lite). "
                "fast — только быстрые. По умолчанию у агентов режим pro."
            )
            return
        agent_name, mode = args[0].lower(), args[1].lower()
        if agent_name not in self.agent_profiles or mode not in {"auto", "fast", "pro"}:
            await update.message.reply_text("Неверные параметры.")
            return
        self.agent_profiles[agent_name].mode = mode
        await update.message.reply_text(f"{agent_name} mode => {mode}")

    async def cmd_image(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        prompt = " ".join(context.args).strip()
        if not prompt:
            await update.message.reply_text("Использование: /image <описание картинки>")
            return
        await self._send_image(update, prompt)

    async def cmd_video(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        prompt = " ".join(context.args).strip()
        if not prompt:
            await update.message.reply_text("Использование: /video <описание анимации>")
            return
        await self._send_video(update, prompt)

    async def cmd_chatid(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Работает в любом чате (без фильтра TELEGRAM_GROUP_ID), чтобы сверить id группы."""
        _ = context
        if not update.message or not update.effective_chat:
            return
        chat = update.effective_chat
        expected = self.settings.group_id
        hint = ""
        if expected and chat.id != expected:
            hint = (
                f"\n\nВ .env сейчас TELEGRAM_GROUP_ID={expected} — он НЕ совпадает с этим чатом. "
                f"Из-за этого бот молча игнорирует обычные сообщения. "
                f"Поставь TELEGRAM_GROUP_ID={chat.id} или TELEGRAM_GROUP_ID=0 для всех групп."
            )
        await update.message.reply_text(
            f"Этот чат: chat_id = {chat.id}\n"
            f"Название: {chat.title or '(личка)'}\n"
            f"Тип: {chat.type}"
            f"{hint}"
        )

    async def cmd_pause(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        if not update.message or not update.effective_chat:
            return
        if self.settings.group_id and update.effective_chat.id != self.settings.group_id:
            return
        self._set_chat_paused(update.effective_chat.id, True)
        await update.message.reply_text(
            "Пауза: в этом чате боты не отвечают. Снять: /resume или «продолжай»."
        )

    async def cmd_resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        if not update.message or not update.effective_chat:
            return
        if self.settings.group_id and update.effective_chat.id != self.settings.group_id:
            return
        self._set_chat_paused(update.effective_chat.id, False)
        await update.message.reply_text("Пауза снята.")

    async def _send_image(self, update: Update, prompt: str) -> None:
        if not update.message:
            return
        try:
            image_bytes = await self.image_gateway.generate(prompt=prompt)
            bio = BytesIO(image_bytes)
            bio.name = "generated.png"
            await update.message.reply_photo(photo=bio, caption=f"Image: {prompt[:180]}")
        except Exception as exc:  # pylint: disable=broad-except
            await update.message.reply_text(
                f"Nano Banana 2 / этот медиа-бот: не удалось сгенерировать изображение. Проверь IMAGE_KEYS.\n{exc}"
            )

    async def _send_video(self, update: Update, prompt: str) -> None:
        if not update.message:
            return
        try:
            video_result = await self.video_gateway.generate_video(prompt=prompt, duration_seconds=8)
            await update.message.reply_text(
                f"Veo 3.1 результат:\n{video_result}\n\n"
                "Если вернулся id, используй его в провайдере для получения финального рендера."
            )
        except Exception as exc:  # pylint: disable=broad-except
            await update.message.reply_text(
                f"Veo 3.1 / этот медиа-бот: не удалось сгенерировать анимацию. Проверь VIDEO_KEYS.\n{exc}"
            )

    @staticmethod
    def _user_text_matches_image(lower_text: str) -> bool:
        hints = (
            "сгенерируй картинку",
            "создай картинку",
            "generate image",
            "/image",
            "нарисуй",
            "картинку",
            "картинка",
            "картинки",
            "изображени",
            "nano banana",
            "nano-banana",
            "нано-банано",
            "nano банано",
            "nano",
            "банано",
            "банана",
            "обложку",
            "обложки",
            "постер",
            "poster",
            "нейроарт",
            "нейро ",
        )
        return any(h in lower_text for h in hints)

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.message.text:
            return
        if self.settings.group_id and update.effective_chat.id != self.settings.group_id:
            self.logger.warning(
                "Сообщение пропущено: chat_id=%s != TELEGRAM_GROUP_ID=%s (plain text не обрабатывается)",
                update.effective_chat.id,
                self.settings.group_id,
            )
            return
        text = update.message.text
        chat_id = update.effective_chat.id
        user_name = update.effective_user.first_name if update.effective_user else "user"

        if self._text_is_pause_command(text):
            self._set_chat_paused(chat_id, True)
            await update.message.reply_text(
                "Пауза включена в этом чате: боты не отвечают (общий флаг для всех процессов на сервере).\n"
                "Снять: «продолжай» или /resume."
            )
            return
        if self._text_is_resume_command(text):
            self._set_chat_paused(chat_id, False)
            await update.message.reply_text("Пауза снята, снова отвечаю.")
            return
        if self._chat_is_paused(chat_id):
            return

        lower_text = text.lower()
        video_intent = any(word in lower_text for word in self.settings.video_keywords)
        image_intent = self._user_text_matches_image(lower_text)

        chat_type = getattr(update.effective_chat, "type", "")
        is_group_chat = chat_type in {"group", "supergroup"}
        bot_username = (getattr(context.bot, "username", "") or "").lower()
        mentioned_this_bot = bool(bot_username and f"@{bot_username}" in lower_text)
        reply_to_this_bot = False
        if update.message.reply_to_message and update.message.reply_to_message.from_user:
            replied_user = update.message.reply_to_message.from_user
            if replied_user.is_bot and replied_user.id == context.bot.id:
                reply_to_this_bot = True
            elif bot_username and (replied_user.username or "").lower() == bot_username:
                reply_to_this_bot = True

        if self.single_agent_mode == "media":
            role_triggered = bool(video_intent or image_intent)
        else:
            role_triggered = any(
                any(word in lower_text for word in profile.trigger_words)
                for profile in self.agent_profiles.values()
            )
        raw_always = os.getenv("SWARM_GROUP_ALWAYS_REPLY", "true").strip().lower()
        group_always = raw_always in ("1", "true", "yes", "on")
        if self.single_agent_mode == "media":
            # Иначе медиа-бот отвечает справкой на каждое текстовое сообщение в группе.
            group_always = False
        project_workflow_intent = (
            self.single_agent_mode == "claude_code"
            and self._looks_like_project_brief(text)
            and (
                mentioned_this_bot
                or reply_to_this_bot
                or "тз" in lower_text
                or "техническое задание" in lower_text
                or "бриф" in lower_text
            )
        )

        # Режим «всем сразу», но обращение к одному: ответ только этому боту (ответ в ветке другого бота или @других из списка офиса).
        if is_group_chat and group_always and (self.single_agent_mode or "") != "media":
            if update.message.reply_to_message and update.message.reply_to_message.from_user:
                ru = update.message.reply_to_message.from_user
                if ru.is_bot and ru.id != context.bot.id:
                    return
            swarm_handles = env_swarm_group_bot_usernames()
            if swarm_handles and bot_username:
                mention_handles = mention_usernames_from_message(update.message)
                targeted = mention_handles & swarm_handles
                if targeted and bot_username not in targeted:
                    return

        # Группа: по умолчанию любое сообщение доходит до всех текстовых ботов (SWARM_GROUP_ALWAYS_REPLY; выкл: false в .env).
        # Медиа-бот по-прежнему только @ / ответ / явный запрос картинки или видео.
        if (
            is_group_chat
            and not group_always
            and not mentioned_this_bot
            and not reply_to_this_bot
            and not role_triggered
            and not project_workflow_intent
        ):
            return

        await self._refresh_chat_context(chat_id, context)
        clean_text = self._strip_bot_mention(text, bot_username)

        if self.single_agent_mode == "media":
            if video_intent:
                await self._send_video(update, clean_text)
                return
            if image_intent:
                await self._send_image(update, clean_text)
                return

            await update.message.reply_text(
                "Это только медиа-бот (Nano Banana 2 — картинки, Veo 3.1 — видео).\n\n"
                "Текстом: напишите «нарисуй …», «nano banana …», «картинка …», или отправьте /image и /video с описанием.\n\n"
                "Частый нюанс: ключ положите в общий файл .env в папке бота как IMAGE_KEYS или STA_MASTER_KEY — "
                "он подхватывается вместе с .env.bot.media."
            )
            return

        if not self.agent_profiles:
            who = self._public_llm_label_for_errors()
            env_var = self._env_key_var_for_role()
            cfg = os.getenv("AI_AGENCY_ENV_FILE", ".env")
            await update.message.reply_text(
                f"{who}: нет рабочих API-ключей для этого бота.\n"
                f"Проверьте {env_var} в файле этого процесса ({cfg}) или общий файл .env в той же папке проекта "
                "(теперь он подтягивается автоматически). Для Gemini можно положить ключи в keys/google_ai_studio.txt. "
                f"SWARM_SINGLE_AGENT={self.single_agent_mode or '—'}."
            )
            return

        self.memory.add(chat_id, "user", clean_text or text, user_name)
        try:
            if project_workflow_intent:
                content = await self.run_team_project_workflow(chat_id, clean_text or text)
                self.memory.add(chat_id, "assistant", content, "ИИ-офис")
                await update.message.reply_text(f"ИИ-офис:\n{content}")
                self.gateway.save_state()
                return

            replies = await self.dispatch(chat_id, clean_text or text)
            for code, content in replies:
                agent_name = self.agent_profiles.get(code).display_name if code in self.agent_profiles else code
                await update.message.reply_text(f"{agent_name}:\n{content}")
            self.gateway.save_state()
        except Exception as exc:  # pylint: disable=broad-except
            self.logger.exception("Dispatch failed: %s", exc)
            who = self._public_llm_label_for_errors()
            err_text = str(exc).lower()
            if "daily_checkin_required" in err_text or "daily discord check-in required" in err_text:
                await update.message.reply_text(
                    f"{who}: ключ FreeTheAI сейчас заблокирован до ежедневного check-in.\n"
                    "Зайди в Discord-сервер, где выдали STA-ключ, выполни команду /checkin, "
                    "подожди 1-2 минуты и напиши боту снова. Код и VPS уже настроены."
                )
                return
            if "concurrency_limit_error" in err_text or "concurrency limit exceeded" in err_text:
                await update.message.reply_text(
                    f"{who}: FreeTheAI сейчас обрабатывает другой запрос по этому STA-ключу. "
                    "Подожди 30-60 секунд и напиши снова. Я уже включил очередь запросов на VPS."
                )
                return
            if self.external_text_fallback_enabled:
                await update.message.reply_text(
                    f"{who}: временно недоступно по лимитам/API. "
                    "Сейчас включён внешний fallback, если это разрешено в настройках."
                )
                return
            await update.message.reply_text(
                f"{who}: временно недоступно (лимиты или квота по ключам KEYS_* для этого бота). "
                "Добавь ключ в пул через .env или keys/*.txt и перезапусти процесс — контекст в памяти сохранён."
            )

    async def start(self) -> None:
        if not self.controller_token:
            raise RuntimeError(
                "Пустой Telegram-токен: задай TELEGRAM_BOT_TOKEN или TOKEN_<роль> "
                "(через BotFather), см. resolve_controller_token / multi-bot.env.example."
            )
        self.app = Application.builder().token(self.controller_token).build()
        self.app.add_handler(CommandHandler("status", self.cmd_status))
        self.app.add_handler(CommandHandler("agents", self.cmd_agents))
        self.app.add_handler(CommandHandler("mode", self.cmd_mode))
        self.app.add_handler(CommandHandler("image", self.cmd_image))
        self.app.add_handler(CommandHandler("video", self.cmd_video))
        self.app.add_handler(CommandHandler("chatid", self.cmd_chatid))
        self.app.add_handler(CommandHandler("pause", self.cmd_pause))
        self.app.add_handler(CommandHandler("resume", self.cmd_resume))
        self.app.add_handler(MessageHandler(tg_filters.TEXT & ~tg_filters.COMMAND, self.handle_text))
        self.logger.info("Swarm started (bot mode), group_id=%s", self.settings.group_id)
        await self.app.initialize()
        await self.app.start()
        await self.app.updater.start_polling()
        stop_event = asyncio.Event()

        def _shutdown(*_args):
            stop_event.set()

        signal.signal(signal.SIGINT, _shutdown)
        signal.signal(signal.SIGTERM, _shutdown)
        await stop_event.wait()
        await self.stop()

    async def stop(self) -> None:
        self.gateway.save_state()
        self.memory.save()
        if self.app:
            await self.app.updater.stop()
            await self.app.stop()
            await self.app.shutdown()


if __name__ == "__main__":
    _env_path = os.getenv("AI_AGENCY_ENV_FILE", ".env")
    orchestrator = SwarmOrchestrator(env_file=_env_path)
    asyncio.run(orchestrator.start())
