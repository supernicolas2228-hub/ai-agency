# `<название проекта>`

Краткое описание (1–2 предложения). Клиент / внутренний проект TrueWebWork.

## Разработка

```bash
# пример — замени на свой менеджер пакетов и команду
pnpm install
pnpm dev
```

Локально откроется: `http://localhost:XXXX` (укажи порт).

## Сборка

```bash
pnpm build
```

Артефакты: `dist/` или `.next/out` — укажи фактически.

## Превью (без VPS)

- После push: **Pull Request** → ссылка превью от **Vercel / Netlify / Cloudflare Pages** (внизу страницы PR), **или**
- **GitHub Pages** (если настроено для статики) — URL: `https://<user>.github.io/<repo>/`

## Деплой на продакшен (VPS) — кратко

1. На сервере: `cd /var/www/<project>` (путь свой).
2. `git pull origin main` (или ветка релиза).
3. `pnpm install --frozen-lockfile` / `pip install -r requirements.txt` — по стеку.
4. `pnpm build` → перезапуск процесса (`pm2 restart …` / `docker compose up -d --build`).
5. Только после **«ок в прод»** владельца; до этого — превью из PR или staging.

_Подставь реальные команды под свой стек._
