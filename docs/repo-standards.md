# Стандарты репозиториев TrueWebWork

Краткий канон для **новых** проектов. Скопируй содержимое `templates/new-project/` в корень репозитория (вместе с `.github/`).

## GitHub — это не «прод-хостинг» по умолчанию

| Назначение | Где |
|------------|-----|
| История кода, PR, обсуждение | **GitHub** |
| Демо / статика без своего сервера | **GitHub Pages** или превью **Vercel / Netlify / Cloudflare Pages** |
| Боты, БД, долгие процессы, прод-домен клиента | **VPS** (или хостинг клиента) после явного **«ок в прод»** |

GitHub **не заменяет** VPS для полноценного бэкенда с БД и воркерами. Схема: разработка и превью → согласование → **деплой на сервер** (`git pull`, Docker, PM2 и т.д.).

## Именование репозиториев

- **Клиентские проекты:** `client-<slug>-<продукт>`  
  Примеры: `client-acme-landing`, `client-rose-tg-bot`, `client-mnogomebel-shop`
- **Внутренние шаблоны, лаборатория, заготовки TrueWebWork:** префикс **`tw-`** или **`truewebwork-`**  
  Примеры: `tw-template-next-landing`, `tw-lab-scroll-morph`, `truewebwork-components`
- **Разовые эксперименты:** `project-2026-<slug>` (год меняй)

Так в списке репозиториев сразу видно «клиент / своё / эксперимент».

## Ветки

- **`develop`** — основная линия разработки.
- **`feature/<кратко>`** — задачи и эксперименты.
- **`main`** — **только** содержимое, уже согласованное к проду; вливать сюда после **«ок в прод»** владельца (или через релизный PR из `develop`).

При необходимости **hotfix** можно `hotfix/<описание>` от `main`, потом merge обратно в `develop`.

## README (обязателен)

В каждом репозитории — файл из шаблона `templates/new-project/README.md`: команда dev, сборка, превью, 5 строк про VPS.

## PR и Dependabot

- Шаблон PR: `templates/new-project/.github/pull_request_template.md` → скопировать в репо как `.github/pull_request_template.md`.
- Dependabot: `templates/new-project/.github/dependabot.yml` — подправь `package-ecosystem` под стек (npm/pip/docker).

## Бэкапы VPS

См. `docs/BACKUPS.md` и строку в `office_secrets.md` (не в git).
