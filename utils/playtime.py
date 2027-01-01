"""Ki mivel játszik? Szerverenkénti játékmenetek rögzítése az év végi Wrappedhez."""

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


BUDAPEST = ZoneInfo("Europe/Budapest")
INTERVAL = 5 * 60
# Ennyi kihagyott mintavétel után (pl. a bot állt) új menetet kezdünk, a kiesett időt nem számoljuk.
MAX_GAP = 2 * INTERVAL + 60


@dataclass(frozen=True)
class Playing:
    guild_id: int
    user_id: int
    game: str
    application_id: int | None = None
    activity_start: float | None = None


def local_date(timestamp):
    return datetime.fromtimestamp(timestamp, BUDAPEST).date().isoformat()


class PlaytimeStore:
    def __init__(self, path=Path("usr/playtime.sqlite3")):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS playtime_guilds (
                    guild_id INTEGER PRIMARY KEY,
                    enabled_by INTEGER NOT NULL,
                    enabled_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS play_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    game TEXT NOT NULL,
                    application_id INTEGER,
                    started_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    ended_at REAL,
                    date TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS play_sessions_open
                    ON play_sessions(guild_id, user_id, game) WHERE ended_at IS NULL;
                CREATE INDEX IF NOT EXISTS play_sessions_guild_date ON play_sessions(guild_id, date);
                CREATE INDEX IF NOT EXISTS play_sessions_user ON play_sessions(guild_id, user_id);
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    # --- szerverenkénti bekapcsolás ---

    def enable(self, guild_id, user_id, *, now=None):
        """True, ha most lett bekapcsolva; False, ha már eddig is ment."""
        now = time.time() if now is None else now
        with closing(self.connect()) as db, db:
            cur = db.execute("INSERT OR IGNORE INTO playtime_guilds (guild_id, enabled_by, enabled_at) VALUES (?, ?, ?)",
                             (guild_id, user_id, now))
            return cur.rowcount == 1

    def disable(self, guild_id):
        """Leállítja a mérést a szerveren; a nyitott menetek lezárulnak, a régi adat megmarad."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            removed = db.execute("DELETE FROM playtime_guilds WHERE guild_id = ?", (guild_id,)).rowcount == 1
            db.execute("UPDATE play_sessions SET ended_at = last_seen_at WHERE guild_id = ? AND ended_at IS NULL",
                       (guild_id,))
            return removed

    def enabled_guilds(self):
        with closing(self.connect()) as db:
            return {row[0] for row in db.execute("SELECT guild_id FROM playtime_guilds")}

    def status(self, guild_id):
        """(bekapcsolás sora vagy None, menetek száma, most nyitott menetek száma)"""
        with closing(self.connect()) as db:
            row = db.execute("SELECT enabled_by, enabled_at FROM playtime_guilds WHERE guild_id = ?",
                             (guild_id,)).fetchone()
            total, running = db.execute(
                "SELECT COUNT(*), COUNT(*) FILTER (WHERE ended_at IS NULL) FROM play_sessions WHERE guild_id = ?",
                (guild_id,)).fetchone()
            return (dict(row) if row else None), total, running

    # --- mintavétel ---

    def record_snapshot(self, playing, *, now=None):
        """Egy mintavétel: a látott menetek folytatódnak/indulnak, a többi lezárul."""
        now = time.time() if now is None else now
        current = {}
        for item in playing:
            current.setdefault((item.guild_id, item.user_id, item.game), item)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            enabled = {row[0] for row in db.execute("SELECT guild_id FROM playtime_guilds")}
            # Amit nem láttunk, vagy túl rég láttunk, az az utolsó észlelésnél véget ért.
            open_rows = db.execute("SELECT id, guild_id, user_id, game, last_seen_at FROM play_sessions "
                                   "WHERE ended_at IS NULL").fetchall()
            still_open = set()
            for row in open_rows:
                key = (row["guild_id"], row["user_id"], row["game"])
                if key in current and row["guild_id"] in enabled and 0 <= now - row["last_seen_at"] <= MAX_GAP:
                    db.execute("UPDATE play_sessions SET last_seen_at = ? WHERE id = ?", (now, row["id"]))
                    still_open.add(key)
                else:
                    db.execute("UPDATE play_sessions SET ended_at = last_seen_at WHERE id = ?", (row["id"],))
            for key, item in current.items():
                # Közben kikapcsolt szerverre nem írunk.
                if key in still_open or item.guild_id not in enabled:
                    continue
                started = self._start_time(item.activity_start, now)
                db.execute("""INSERT INTO play_sessions
                    (guild_id, user_id, game, application_id, started_at, last_seen_at, date)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                           (item.guild_id, item.user_id, item.game, item.application_id, started, now,
                            local_date(started)))

    @staticmethod
    def _start_time(activity_start, now):
        # A Discord által adott kezdést elfogadjuk, de legfeljebb egy mintavételnyit megyünk vissza,
        # különben a bot leállása alatti időt is beszámolnánk.
        if activity_start is None or activity_start > now:
            return now
        return max(activity_start, now - INTERVAL)

    def close_all(self):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE play_sessions SET ended_at = last_seen_at WHERE ended_at IS NULL")

    def sessions(self):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM play_sessions ORDER BY id")]
