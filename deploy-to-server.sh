#!/usr/bin/env bash
# Использование на своей машине (не на сервере):
#   export DEPLOY_USER=root          # или ubuntu / твой пользователь SSH
#   export DEPLOY_HOST=1.2.3.4       # IP или домен VPS
#   export DEPLOY_PATH=/opt/ai-agency
#   chmod +x deploy-to-server.sh
#   ./deploy-to-server.sh
#
# Первый раз на сервере: sudo apt install -y python3 python3-pip nodejs npm
#                       sudo npm i -g pm2
set -euo pipefail

: "${DEPLOY_USER:?Укажи: export DEPLOY_USER=имя_пользователя}"
: "${DEPLOY_HOST:?Укажи: export DEPLOY_HOST=сервер_ip_или_dns}"
DEPLOY_PATH="${DEPLOY_PATH:-/opt/ai-agency}"

HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$HERE"

echo "==> Синхронизация в ${DEPLOY_USER}@${DEPLOY_HOST}:${DEPLOY_PATH}"

ssh "${DEPLOY_USER}@${DEPLOY_HOST}" "mkdir -p '${DEPLOY_PATH}'"

tar czf - \
  --exclude='.git' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='logs' \
  . | ssh "${DEPLOY_USER}@${DEPLOY_HOST}" "cd '${DEPLOY_PATH}' && tar xzf -"

echo "==> Установка зависимостей и PM2 на сервере"

ssh "${DEPLOY_USER}@${DEPLOY_HOST}" bash <<REMOTE
set -euo pipefail
cd '${DEPLOY_PATH}'
python3 -m pip install --user -q -r requirements.txt || python3 -m pip install -q -r requirements.txt
command -v pm2 >/dev/null 2>&1 || { echo "Установи pm2: sudo npm i -g pm2"; exit 1; }

pm2 delete swarm-gemini swarm-claude-code swarm-kimi swarm-perplexity swarm-media 2>/dev/null || true
pm2 start ecosystem.config.cjs
pm2 save
pm2 status
REMOTE

echo "==> Готово. Логи: ssh ${DEPLOY_USER}@${DEPLOY_HOST} 'pm2 logs'"
