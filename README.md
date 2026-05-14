# AI Agency: Telegram Swarm 24/7

Репозиторий на GitHub: **https://github.com/supernicolas2228-hub/ai-agency**

## Что это
Мультиагент в Telegram с общей памятью чата и ротацией ключей без потери прогресса.
Агенты: `Gemini` SMM, `Claude` бизнес-SMM (+ смысловой «поиск»), `Claude Code`, `Cursor` (GPT).
Отдельные боты Kimi и Perplexity отключены; их STA можно держать в пуле `KEYS_CLAUDE` / `KEYS_GPT`. Медиа: `Nano Banana` + `Veo 3.1` отдельным ботом.

Главная фича: если один ключ ловит лимит, система переключает запрос на следующий ключ
в том же пуле (для той же модели), сохраняя контекст переписки.

## GitHub (бесплатно, в репозитории)

- **Actions → CI** (`.github/workflows/ci.yml`): синтаксис Python, `test_rotation.py`, сборка Docker.
- **Dependabot** (`.github/dependabot.yml`): еженедельные PR для **pip**, **GitHub Actions** и **Docker** base image.
- **Шаблоны**: PR — `.github/pull_request_template.md`; баг — `.github/ISSUE_TEMPLATE/bug_report.md`; **SECURITY.md**.
- **CODEOWNERS** — `.github/CODEOWNERS` (запрос ревью у `@supernicolas2228-hub` по умолчанию; при необходимости пополни командой).
- **Dependabot auto-merge** — `.github/workflows/dependabot-auto-merge.yml` (только **patch/minor**). В репозитории включи **Settings → General → Allow auto-merge** и разреши **Squash merge** (workflow использует `--squash`), иначе шаг merge может не сработать.
- **Ruff** — `ruff.toml` + шаг в **CI** (`ruff check` по `core`, `agents`, `integrations` и основным скриптам).

После **push** на GitHub при желании в **Settings → Branches** включи правила для `main` (например обязательный успешный CI) — настраивается только в веб-интерфейсе, тариф бесплатный.

Отдельно на диске (рядом с этой папкой): **`cf-pages-demo`** — минимальный сайт + **GitHub Action** деплоя на Cloudflare при push в `main` (в репо нужен секрет **`CLOUDFLARE_API_TOKEN`**). Подробности в `cf-pages-demo/README.md`.

## Основные файлы
- `swarm_pyrogram.py` — главный оркестратор с `/status`, `/agents`, `/mode`.
- `core/stateful_rotation.py` — hot-swap `KeyPool`, retry, сохранение state.
- `office_brief.md` — шпаргалка офиса для промптов ботов.
- `docs/repo-standards.md` — стандарты имён репо, веток, GitHub vs VPS.
- `docs/workflow-github-preview.md` — **как смотреть сайт по ссылке и править через push без VPS** (Vercel/Netlify); SSH и скрипт **`scripts/add-github-ssh-key.ps1`** (добавить ключ через `gh`, без вставки в форму).
- `templates/new-project/` — README + `.github` для копирования в новые репозитории.
- `logs/swarm_memory.json` — общая память команды.
- `logs/keypool_state.json` — сохраненный статус ключей.

## .env формат
- `TOKEN_GEMINI` — токен Telegram-бота (контроллер).
- `KEYS_GEMINI`, `KEYS_CLAUDE`, `KEYS_CLAUDE_CODE`, `KEYS_GPT` — ключи через запятую (или файл `keys/*.txt`).
- `MODEL_*_FAST`, `MODEL_*_PRO` — две версии каждой модели.
- `API_BASE_URL` и `STA_MASTER_KEY` — шлюз и мастер-ключ для медиа (`https://api.freetest.xyz/v1`).
- `IMAGE_*` — Nano Banana 2.
- `VIDEO_*` — Veo 3.1.
- `TELEGRAM_GROUP_ID=0` — отвечать везде, иначе укажите ID целевой группы.

## Группы Telegram: чтобы боты видели сообщения и отвечали
1. Добавьте бота в группу и выдайте права на отправку сообщений (и при необходимости медиа).
2. В BotFather для каждого бота: **Bot Settings → Group Privacy → Turn off** (disable privacy — бот видит все сообщения в группе, не только команды и упоминания).
3. Упоминайте бота `@username_bot` или используйте команды `/status`, `/image`, и т.д.
4. Если задан `TELEGRAM_GROUP_ID`, оркестратор отвечает **только** в этом чате (удобно для одной «рабочей» группы).
5. Отдельный Telegram-токен на роль (`TOKEN_GPT`, `TOKEN_CLAUDE`) — опционально: тогда поднимайте второй процесс `swarm_pyrogram.py` с другим `.env` или `AI_AGENCY_ENV_FILE`.

## Деплой через Docker (рекомендуется)
```bash
apt update && apt install -y docker.io docker-compose-plugin
cd /ai-agency
cp .env.swarm.example .env
# заполни .env токенами и ключами
docker compose up -d --build
docker compose logs -f ai-agency-swarm
```

## Деплой через PM2
```bash
apt update && apt install -y python3 python3-pip nodejs npm
npm i -g pm2
cd /ai-agency
pip3 install -r requirements.txt
pm2 start swarm_pyrogram.py --name ai-agency-swarm --interpreter python3
pm2 save
pm2 status
```

## Выгрузка с ПК на VPS и запуск (скрипты)
С машины, где лежит проект (нужны `ssh` и ключ/пароль к серверу):

**Linux / macOS / Git Bash:**
```bash
export DEPLOY_USER=ubuntu
export DEPLOY_HOST=ТВОЙ_IP_ИЛИ_ДОМЕН
export DEPLOY_PATH=/opt/ai-agency
chmod +x deploy-to-server.sh
./deploy-to-server.sh
```

**Windows PowerShell** (в папке `ai-agency`): задай `$env:DEPLOY_USER`, `$env:DEPLOY_HOST`, затем `.\deploy-to-server.ps1`

На сервере один раз: `sudo apt install -y python3 python3-pip nodejs npm`, `sudo npm i -g pm2`.  
После деплоя: `ssh user@host 'pm2 logs'` — смотри ошибки; в группе проверь `/chatid` и `TELEGRAM_GROUP_ID`.

## Несколько Telegram-ботов (свой токен на роль)
У каждого бота в BotFather — **свой токен** и **свой процесс** polling. Иначе Telegram не будет отдавать сообщения второму боту.

1. Скачай `multi-bot.env.example`, разбей на файлы `.env.bot.gemini`, `.env.bot.claude`, … и подставь **TELEGRAM_BOT_TOKEN** + **KEYS_***.
2. Запуск всех ролей: `pm2 start ecosystem.config.cjs` (или `./pm2-start-all.sh` из каталога `ai-agency`).
3. Каждый процесс пишет свой `logs/errors_<роль>.log`, `swarm_memory_<роль>.json`, `keypool_state_<роль>.json` — файлы не конфликтуют.

Переменные: `SWARM_SINGLE_AGENT=gemini|claude|claude_code|gpt|media`, опционально `SWARM_STATE_SUFFIX` для имён файлов.

### Нет ответов на обычные сообщения в группе
1. **`TELEGRAM_GROUP_ID`** — если задан не тот id супергруппы, бот **молча игнорирует** весь обычный текст. В группе выполни **`/chatid`** (у каждого процесса свой бот) и выставь в `.env.bot.*` то же число или **`TELEGRAM_GROUP_ID=0`** (отвечать везде, где добавлен бот). Положительное число без минуса в `.env` автоматически приводится к формату Bot API (`-100…`).
2. **Group Privacy в BotFather** — для **каждого** бота с аккаунта-владельца: Turn **off**, иначе бот не видит сообщения без `/` и без упоминания.
3. Смотри логи процесса: при несовпадении чата будет строка `chat_id=... != TELEGRAM_GROUP_ID=...`.

## Команды в Telegram
- `/status` — состояние key pools.
- `/agents` — список агентов и активный fast/pro режим.
- `/mode <agent> <auto|fast|pro>` — вручную переключить режим.
- `/image <prompt>` — генерация изображения через Nano Banana 2.
- `/video <prompt>` — генерация анимации через Veo 3.1.

## SLA логика (строго)
Система продолжает отвечать, пока в пуле есть хотя бы 1 рабочий ключ.
Остановка считается ошибкой только если exhausted/cooldown у всех ключей модели одновременно.
