"""Ki mivel játszik? Játékmenetek rögzítése az év végi Wrappedhez."""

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
                CREATE TABLE IF NOT EXISTS play_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    game TEXT NOT NULL,
                    application_id INTEGER,
                    started_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    ended_at REAL,
                    date TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS play_sessions_open
                    ON play_sessions(user_id, game) WHERE ended_at IS NULL;
                CREATE INDEX IF NOT EXISTS play_sessions_user ON play_sessions(user_id, ended_at);
                CREATE INDEX IF NOT EXISTS play_sessions_date ON play_sessions(date);
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def record_snapshot(self, playing, *, now=None):
        """Egy mintavétel: a látott menetek folytatódnak/indulnak, a többi lezárul."""
        now = time.time() if now is None else now
        current = {}
        for item in playing:
            current.setdefault((item.user_id, item.game), item)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            # Amit nem láttunk, vagy túl rég láttunk, az az utolsó észlelésnél véget ért.
            open_rows = db.execute(
                "SELECT id, user_id, game, last_seen_at FROM play_sessions WHERE ended_at IS NULL").fetchall()
            still_open = set()
            for row in open_rows:
                key = (row["user_id"], row["game"])
                if key in current and 0 <= now - row["last_seen_at"] <= MAX_GAP:
                    db.execute("UPDATE play_sessions SET last_seen_at = ? WHERE id = ?", (now, row["id"]))
                    still_open.add(key)
                else:
                    db.execute("UPDATE play_sessions SET ended_at = last_seen_at WHERE id = ?", (row["id"],))
            for key, item in current.items():
                if key in still_open:
                    continue
                started = self._start_time(item.activity_start, now)
                db.execute("""INSERT INTO play_sessions
                    (user_id, game, application_id, started_at, last_seen_at, date)
                    VALUES (?, ?, ?, ?, ?, ?)""",
                           (item.user_id, item.game, item.application_id, started, now, local_date(started)))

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
