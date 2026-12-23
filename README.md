# DePIN & Bandwidth Earnings Dashboard

A lightweight, self-hosted dark-mode dashboard that tracks **Storj**, **Honeygain**, **Grass**, **EarnApp**, and **Traffmonetizer** earnings in one place.

- **Zero external Python dependencies** (pure Python 3.12 stdlib + SQLite).
- **Auto-polls every 5 minutes** (configurable) and stores daily history locally.
- **Manual entry fallback** for any unconfigured provider (4-decimal precision).
- **LAN / VPN restricted by default** (`ALLOWED_CIDRS`)—put it behind a reverse proxy for HTTPS if accessing remotely.

## Quick Start (Docker Compose)

1. Copy the example environment file and fill in whichever providers you want to poll:
   ```bash
   cp .env.example .env
   ```
2. Start the dashboard:
   ```bash
   docker compose up -d --build
   ```
3. Open `http://<host-ip>:8787` in your browser.

## Getting Provider Tokens

| Provider | Env Variable(s) | Where to Find |
| :--- | :--- | :--- |
| **Storj** | `STORJ_URL` | Your Storj node's local dashboard URL (e.g., `http://192.168.1.50:14002`) |
| **Honeygain** | `HONEYGAIN_EMAIL`, `HONEYGAIN_PASSWORD` | Your Honeygain login (optional `HONEYGAIN_BONUS_USD` subtracts signup bonuses) |
| **EarnApp** | `EARNAPP_REFRESH_TOKEN` | Browser DevTools → Cookies on `earnapp.com/dashboard` → `oauth-refresh-token` |
| **Grass** | `GRASS_ACCESS_TOKEN` | Browser DevTools → Network/Local Storage on `app.grass.io` → `Authorization` token |
| **Traffmonetizer** | `TRAFFMONETIZER_AUTH_TOKEN` | Browser DevTools → Application → Local Storage on `https://app.traffmonetizer.io` → `authToken` *(note: Traffmonetizer moved from `.com` to `.io` in Nov 2026; polls `data.traffmonetizer.io/api/app_user/get_balance`)* |

Leave any provider blank in `.env` to skip live polling for it.

## Running Without Docker

Requires Python 3.9+.

```bash
cp .env.example .env
python3 server.py
```

SQLite data is saved under `./data/earnings.db`.

## API Endpoints

- `GET /` — Dashboard UI
- `GET /api/summary` — JSON totals, latest per-source breakdown, and 14-day daily history
- `POST /api/refresh` — Trigger an immediate live poll
- `POST /api/manual` — Save a manual entry (`source`, `daily_usd`, `monthly_usd`, `all_time_usd`, `notes`)
- `GET /healthz` — Liveness probe (`ok`)

## Security Note

Keep `.env` out of version control and protect public exposure behind a reverse proxy with authentication (this app uses IP allowlisting via `ALLOWED_CIDRS` rather than built-in user login).

## More Self-Hosted / Developer Tools

Looking for lightweight REST APIs for Markdown extraction, PDFs, QR/images, RSS/sitemaps, email/SSL checks, and SEO audits? Check out [rapidapi-utilities-python](https://github.com/michaelmcbryar-creator/rapidapi-utilities-python).

## Turnkey Multi-Node Starter Kit

Want to spin up **Honeygain, Traffmonetizer, EarnApp, Grass Desktop (noVNC), and this dashboard together** from one `.env` file and one `docker compose` command?

- [Get the Starter Kit on Ko-fi](https://ko-fi.com/s/b3ef5076fd) ($5, pay-what-you-want)
- [Get the Starter Kit on Gumroad](https://mcbryar0.gumroad.com/l/depin-docker-kit) ($5 — includes Compose `profiles`, memory limits, `10m x 3` log rotation, and setup/troubleshooting guide)
