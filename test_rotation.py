from __future__ import annotations

import asyncio
import os
from pathlib import Path

from dotenv import load_dotenv

from core.key_manager import KeyManager


async def main() -> None:
    root = Path(__file__).resolve().parent
    load_dotenv(root / ".env")
    km = KeyManager(env_file=str(root / ".env"))
    provider = "openrouter"

    # Для демонстрации добавляем тестовые ключи, если файл пустой.
    key_file = root / "keys" / "openrouter.txt"
    if not [x for x in key_file.read_text(encoding="utf-8").splitlines() if x.strip() and not x.strip().startswith("#")]:
        key_file.write_text("test_key_1\ntest_key_2\ntest_key_3\n", encoding="utf-8")
        km.reload_keys()

    print("Sending 5 requests simulation:")
    for i in range(1, 6):
        key = await km.get_active_key(provider)
        print(f"{i}. provider={provider} key={key}")
        if i == 2:
            # Симуляция rate limit на втором запросе.
            km.mark_key_error(key, 429, provider)
            print(f"   -> 429 on {key}, cooldown enabled")

    print("\nStats:")
    stats = km.get_stats()
    print(stats[provider])
    km.save_state()


if __name__ == "__main__":
    os.environ.setdefault("KEY_COOLDOWN_SECONDS", "60")
    asyncio.run(main())
