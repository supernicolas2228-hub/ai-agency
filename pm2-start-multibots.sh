#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v pm2 >/dev/null 2>&1; then
  echo "Установи pm2: npm i -g pm2"
  exit 1
fi

# Заполните TELEGRAM_BOT_TOKEN в каждом .env.bot.* перед стартом
if ! ls .env.bot.* >/dev/null 2>&1; then
  echo "Нет файлов .env.bot.* в $(pwd)"
  exit 1
fi

pm2 delete swarm-gemini swarm-claude swarm-claude-code swarm-gpt swarm-kimi swarm-perplexity swarm-media 2>/dev/null || true
# Полный набор в ecosystem.config.cjs: 4 текстовых + медиа (Kimi/Perplexity нет в PM2).
# Старые процессы swarm-kimi / swarm-perplexity удаляются строкой pm2 delete выше.
pm2 start ecosystem.config.cjs
pm2 save
pm2 status
