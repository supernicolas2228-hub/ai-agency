#!/bin/bash
set -e

echo "[1/5] Проверка Python 3.10+"
python3 - <<'PY'
import sys
assert sys.version_info >= (3, 10), "Python 3.10+ required"
print("Python:", sys.version)
PY

echo "[2/5] Установка зависимостей"
python3 -m pip install -r requirements.txt

echo "[3/5] Проверка ключей"
for file in keys/*.txt; do
  count=$(grep -cv '^\s*$' "$file" || true)
  echo " - $file => $count"
done

echo "[4/5] Запуск orchestrator.py через pm2 (ai-agency)"
if ! command -v pm2 >/dev/null 2>&1; then
  echo "pm2 не установлен. Установи: npm i -g pm2"
  exit 1
fi
pm2 delete ai-agency >/dev/null 2>&1 || true
pm2 start orchestrator.py --name ai-agency --interpreter python3

echo "[5/5] Статус процесса"
pm2 status ai-agency
