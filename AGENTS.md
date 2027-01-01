# AGENTS.md — ruinBot

Hungarian Discord bot ("cirkadián adjusztment", not a real robot) built on discord.py 2.x.

## Project
- Entry point: `main.py` — creates `commands.Bot` (prefix `r!`, slash tree), opens SQLite at `usr/db.sqlite` in `on_ready`, loads every `cogs/*.py` as an extension, syncs slash commands to a hardcoded guild.
- Config: `.env` (see `.env-example`) — `DISCORD_TOKEN`, `CHANNEL` (required); `MORNING_HOUR` and `MORNING_MINUTE` are required for the morning cog to load and specify UTC. `IMGFLIP_USER/PASS`, `BOT_FRIENDS`, `SPECIAL_DATE/ADJECTIVE`, `CZ/CZ_SERV`, `KOZEL_*`, `MUSICBOT_*`, and `VOCARD_IDS` are optional settings/credentials for individual features, read via `os.getenv`.
- Data/state lives in `usr/`: `db.sqlite` (soma tables), `markov/<guild_id>/<channel_id>.txt` text corpora, `markov_config.json`, `holidays.json` (API cache), and persistent settings in `linkfixer.json`, `rolepicker_roles.json`, and `teletal_config.json`; `playtime.sqlite3` holds play sessions. This dir is volume-mounted in production.
- Static assets in `res/` (fonts, templates, namedays, demotivator JSON).

## Commands
- Run from the repository root with Python 3.12 (matching Docker): `python main.py`. Ensure `usr/` exists before starting.
- Install deps: `pip install -r requirements.txt` (venv already at `.venv/`).
- Tests: `unittest` tests live in `tests/`; run with `python -m unittest discover -s tests`.
- Production: Dockerfile + `docker-compose.yml` (image `ghcr.io/kassh7/ruinbot`); CI at `.github/workflows/main.yml` builds & deploys to a VPS on push to `master`.
- Captchas are built from the markov dataset; the old `captcha-proxy/` sidecar is gone.

## Architecture
- `cogs/markov.py` — the core: stores per-channel corpora and combines them into per-guild Markov (markovify) models, bot-friend ping replies (`BOT_FRIENDS`), meme/motivator generation with Pillow. Largest cog (~1200 lines).
- `cogs/captcha.py` — generates captcha images with Pillow from words in the Markov corpora.
- `cogs/morning.py` — daily "morning" post: scrapes + generates day/month content, Hungarian namedays (`res/namedays_hu_mmdd.json`).
- `cogs/soma.py` — gambling/cooldown game; SQLite tables created in `main.py` (`soma`, `somacd`, `soma_tries`, `soma_wins`).
- `cogs/holidays.py` — Hungarian public holidays via `utils/holiday_cache.py` (caches API to `usr/holidays.json`, timezone `Europe/Budapest`).
- Others: `teletal` (Teletál food-order reminders), `steam_release` (game lookup and Discord event creation on request, including custom dates; no continuous release tracking), `rolepicker`, `kifogas` (excuses from `res/kifogasok.json`), `linkfixer` (X/IG/Reddit/TikTok/Facebook embed links + language suffix buttons), `cz`, `grok`, `vocardcleanup`, `util` (owner commands: `r!sync`, musicbot control).
- `cogs/playtime.py` + `utils/playtime.py` — owner-only, per-guild opt-in (`/jatekido bekapcs|kikapcs|allapot`, guild-only, default-disabled, runtime `bot.is_owner` check; enabled guilds in `playtime_guilds`). Every 5 min records each member's "Playing" activity in enabled guilds as sessions in `usr/playtime.sqlite3` (`play_sessions`: guild_id, user_id, game, application_id, started_at, last_seen_at, ended_at, date in Europe/Budapest). Per guild, not global: a user in two enabled guilds gets rows in both. Data only for a future per-server gaming Wrapped. Sessions end at their last sighting; gaps > ~11 min (bot downtime) start a new session; disabling closes open sessions and keeps history. Needs the Presence privileged intent enabled in the Developer Portal.
- Each cog defines a `commands.Cog` subclass + `async def setup(bot)` at module bottom.

## Conventions
- Casual Hungarian tone in user-facing strings and comments; keep it.
- Logs to `ruinbot.log` + console, configured once in `main.py` (discord logger silenced to WARNING). Prefer `logging.getLogger(__name__)`-style loggers for new runtime messages; many existing cogs still use `print()`.
- No configured type checker or linter; type annotations are used in parts of the code. Follow the surrounding style.
- `allowed_mentions` is restrictive (roles/users/everyone off) at the bot level — don't re-enable broad mentions.
- Don't commit `.env`, `ruinbot.log`, or `usr/` state (see `.gitignore`).

## Timers
- `cogs/timers.py` exposes guild-only `/timer indit`, `nullaz`, `allapot`, `lista`, `torles` commands; `utils/timers.py` owns transactional storage in `usr/timers.sqlite3`.
- Named timers are shared by all members of a guild. Creation starts the first interval; resets close an interval and start the next. Average/min/max exclude the currently running interval. Names are Unicode-normalized and case-insensitive within a guild.
- Deletion removes the timer and reset history, requires explicit confirmation, and is restricted to its creator or members with Manage Server. No new configuration/dependencies.

## Vikunja tracking
- Instance: https://smackdog.kas.sh. Repository: https://github.com/kassh7/ruinBot. Dedicated project **ruinBot**, project ID **3**, manual Kanban view ID **12**. Do not use carpetslop or Inbox.
- Buckets: Backlog **9** (default), Ready **12**, In progress **10**, To verify **13**, Done **11** (done bucket). Labels: bug **1**, feature **2**, polish **3**, proposal **4**.
- Deduplicate relevant open tasks before creating work. Start selected implementation in In progress. Behavior changes await explicit user acceptance in To verify (`done=false`); verified documentation/setup can close after checks. Record outcome, files, verification and limitations. No automatic push/deploy authorization.
- See `PROJECT_STATE.md` for current task status and pending tracker synchronization.
