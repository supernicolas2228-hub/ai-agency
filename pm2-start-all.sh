#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/ai-agency}"
cd "$PROJECT_DIR"

if ! command -v pm2 >/dev/null 2>&1; then
  echo "pm2 not found. Install with: npm i -g pm2"
  exit 1
fi

pm2 start ecosystem.config.cjs
pm2 save
pm2 status
