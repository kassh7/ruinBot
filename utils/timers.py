"""Szerverenként közös, újraindítást túlélő stopperórák."""

import sqlite3
import time
import unicodedata
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path


PAGE_SIZE = 10


class TimerError(Exception):
    """A felhasználónak is megmutatható hiba."""


def timer_name(value):
    name = " ".join(unicodedata.normalize("NFKC", value).split())
    if not 1 <= len(name) <= 80 or any(unicodedata.category(c).startswith("C") for c in name):
        raise TimerError("Adj az órának egy 1–80 karakteres, olvasható nevet.")
    return name, name.casefold()


@dataclass(frozen=True)
class Timer:
    id: int
    guild_id: int
    name: str
    creator_id: int
    created_at: float
    last_reset_at: float
    last_reset_by: int
    reset_count: int
    total_seconds: float
    shortest: float | None
    longest: float | None

    @property
    def average(self):
        return self.total_seconds / self.reset_count if self.reset_count else None

    def elapsed(self, now=None):
        return max(0, (time.time() if now is None else now) - self.last_reset_at)


TIMER_QUERY = """
    SELECT t.id, t.guild_id, t.name, t.creator_id, t.created_at,
           t.last_reset_at, t.last_reset_by, COUNT(r.id) AS reset_count,
           COALESCE(SUM(r.duration), 0) AS total_seconds,
           MIN(r.duration) AS shortest, MAX(r.duration) AS longest
    FROM timers t LEFT JOIN timer_resets r ON r.timer_id = t.id
"""


class TimerStore:
    def __init__(self, path=Path("usr/timers.sqlite3")):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS timers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    name_key TEXT NOT NULL,
                    creator_id INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    last_reset_at REAL NOT NULL,
                    last_reset_by INTEGER NOT NULL,
                    UNIQUE(guild_id, name_key)
                );
                CREATE TABLE IF NOT EXISTS timer_resets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timer_id INTEGER NOT NULL REFERENCES timers(id) ON DELETE CASCADE,
                    reset_at REAL NOT NULL,
                    user_id INTEGER NOT NULL,
                    duration REAL NOT NULL CHECK(duration >= 0)
                );
                CREATE INDEX IF NOT EXISTS timer_resets_timer ON timer_resets(timer_id);
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def _get(self, db, guild_id, name_key):
        row = db.execute(TIMER_QUERY + " WHERE t.guild_id = ? AND t.name_key = ? GROUP BY t.id",
                         (guild_id, name_key)).fetchone()
        if row is None:
            raise TimerError("Ilyen óra nincs ezen a szerveren. Nézd meg a `/timer lista` parancsot.")
        return Timer(**dict(row))

    def create(self, guild_id, user_id, name, *, now=None):
        name, key = timer_name(name)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM timers WHERE guild_id = ? AND name_key = ?",
                          (guild_id, key)).fetchone():
                raise TimerError("Ilyen nevű óra már ketyeg. Nullázáshoz: `/timer nullaz`.")
            started = time.time() if now is None else now
            db.execute("""INSERT INTO timers
                (guild_id, name, name_key, creator_id, created_at, last_reset_at, last_reset_by)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                       (guild_id, name, key, user_id, started, started, user_id))
            return self._get(db, guild_id, key)

    def get(self, guild_id, name):
        _, key = timer_name(name)
        with closing(self.connect()) as db:
            return self._get(db, guild_id, key)

    def reset(self, guild_id, user_id, name, *, now=None):
        _, key = timer_name(name)
        with closing(self.connect()) as db, db:
            # A nullázások sorban állnak; az időt is csak a zár után mérjük.
            db.execute("BEGIN IMMEDIATE")
            timer = self._get(db, guild_id, key)
            reset_at = time.time() if now is None else now
            duration = reset_at - timer.last_reset_at
            if duration < 0:
                raise TimerError("A gép órája visszafelé ment. Próbáld újra később.")
            db.execute("INSERT INTO timer_resets (timer_id, reset_at, user_id, duration) VALUES (?, ?, ?, ?)",
                       (timer.id, reset_at, user_id, duration))
            db.execute("UPDATE timers SET last_reset_at = ?, last_reset_by = ? WHERE id = ?",
                       (reset_at, user_id, timer.id))
            return self._get(db, guild_id, key), duration

    def list_page(self, guild_id, page=1):
        if page < 1:
            raise TimerError("Az oldalszám legalább 1 legyen.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            count = db.execute("SELECT COUNT(*) FROM timers WHERE guild_id = ?", (guild_id,)).fetchone()[0]
            pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
            if page > pages:
                raise TimerError(f"Ennyi oldal nincs. Összesen {pages} oldal van.")
            rows = db.execute(TIMER_QUERY + """ WHERE t.guild_id = ? GROUP BY t.id
                ORDER BY t.name_key, t.id LIMIT ? OFFSET ?""",
                              (guild_id, PAGE_SIZE, (page - 1) * PAGE_SIZE)).fetchall()
            return [Timer(**dict(row)) for row in rows], pages

    def names(self, guild_id, current):
        needle = unicodedata.normalize("NFKC", current).casefold()
        with closing(self.connect()) as db:
            # instr nem kezeli SQL-helyettesítőként a % és _ karaktereket.
            return [row[0] for row in db.execute("""SELECT name FROM timers
                WHERE guild_id = ? AND instr(name_key, ?) > 0 ORDER BY name_key LIMIT 25""",
                                                (guild_id, needle))]

    def delete(self, guild_id, user_id, name, can_manage=False):
        _, key = timer_name(name)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            timer = self._get(db, guild_id, key)
            if timer.creator_id != user_id and not can_manage:
                raise TimerError("Ezt az órát csak az indítója vagy egy Manage Server jogú tag törölheti.")
            db.execute("DELETE FROM timers WHERE id = ?", (timer.id,))
            return timer
