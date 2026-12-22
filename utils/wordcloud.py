"""Szófelhő: user/év parse, szótárazás, tartós index és szerény rajzolás."""

import math
import random
import re
import sqlite3
import threading
import unicodedata
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont


BUDAPEST = ZoneInfo("Europe/Budapest")
MAX_WORDS = 200  # a sűrű referenciafelhő kb. ennyi szót mutat
MAX_USERS = 10
MIN_YEAR = 2025
MIN_WORD_LEN = 2
MAX_WORD_LEN = 32
IMAGE_WIDTH = 1200
IMAGE_HEIGHT = 900
FONT_PATH = Path(__file__).resolve().parents[1] / "res" / "DejaVuSans-Bold.ttf"

MENTION = re.compile(r"<@!?([0-9]{1,19})>")
ROLE_OR_EVERYONE = re.compile(r"<@&[0-9]{1,19}>|@everyone|@here", re.IGNORECASE)
STRIP_RE = re.compile(
    r"https?://\S+|www\.\S+|<a?:\w+:\d+>|<[@#][!&]?\d+>|<:\w+:\d+>",
    re.IGNORECASE,
)
WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)

# A referenciafelhőn a rövid magyar szavak is kellenek a hézagokba.
# Csak a Discordos zajt dobjuk ki, hogy a felhő sűrű maradjon.
STOPWORDS = frozenset({
    "xd", "xdd", "xddd", "lol", "lmao", "www", "hhh", "hah", "haha", "hahaha",
    "http", "https",
})

PALETTE = (
    (168, 72, 214),    # lila
    (92, 126, 255),    # kék
    (242, 214, 64),    # sárga
    (86, 214, 92),     # zöld
    (64, 230, 214),    # cián
    (242, 92, 176),    # pink
    (255, 146, 64),    # narancs
    (186, 96, 255),    # világos lila
    (120, 210, 255),   # világos kék
    (255, 214, 96),    # világos sárga
)


def word_color(index, total):
    return PALETTE[index % len(PALETTE)]


class WordcloudError(Exception):
    """A felhasználónak is megmutatható hiba."""


def parse_users(text):
    if not isinstance(text, str) or not text.strip():
        raise WordcloudError("Jelölj meg legalább egy usert, pl. `@példa1 @példa2 @példa3`.")
    if ROLE_OR_EVERYONE.search(text):
        raise WordcloudError("Szerepkört vagy @everyone-t ne jelölj, csak usereket.")
    ids = []
    seen = set()
    for match in MENTION.finditer(text):
        user_id = int(match[1])
        if user_id <= 0 or user_id > 2**63 - 1 or user_id in seen:
            continue
        seen.add(user_id)
        ids.append(user_id)
    leftover = MENTION.sub(" ", text)
    leftover = re.sub(r"\s+", " ", leftover).strip()
    if leftover:
        raise WordcloudError("A usereket Discord-taggel add meg, pl. `@példa1 @példa2 @példa3`.")
    if not ids:
        raise WordcloudError("Jelölj meg legalább egy usert, pl. `@példa1 @példa2 @példa3`.")
    if len(ids) > MAX_USERS:
        raise WordcloudError(f"Egyszerre legfeljebb {MAX_USERS} usert lehet megjelölni.")
    return tuple(ids)


def parse_year(value, *, now=None):
    if value is None:
        raise WordcloudError("Add meg az évet: 2025-től, vagy `all` az összes eddigi évre.")
    text = str(value).strip().casefold()
    if text == "all":
        return None
    if not re.fullmatch(r"[0-9]{4}", text):
        raise WordcloudError("Az év 2025, 2026, … vagy `all` legyen.")
    year = int(text)
    current = (now or datetime.now(BUDAPEST)).astimezone(BUDAPEST).year
    if year < MIN_YEAR:
        raise WordcloudError(f"Az év {MIN_YEAR}-től kérhető, vagy `all`.")
    if year > current:
        raise WordcloudError(f"A {year}-es év még nincs itt. Most {current} van, vagy írd: `all`.")
    return year


def year_choices(now=None):
    current = (now or datetime.now(BUDAPEST)).astimezone(BUDAPEST).year
    years = [str(year) for year in range(MIN_YEAR, current + 1)]
    return ["all", *years]


def message_year(created_at):
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return created_at.astimezone(BUDAPEST).year


def tokenize(text):
    if not text:
        return []
    cleaned = STRIP_RE.sub(" ", text)
    cleaned = unicodedata.normalize("NFKC", cleaned)
    words = []
    for raw in WORD_RE.findall(cleaned):
        if not MIN_WORD_LEN <= len(raw) <= MAX_WORD_LEN:
            continue
        key = raw.casefold()
        if key in STOPWORDS:
            continue
        words.append((key, raw))
    return words


def count_words(texts):
    counts = Counter()
    displays = {}
    display_counts = Counter()
    for text in texts:
        for key, raw in tokenize(text):
            counts[key] += 1
            display_counts[(key, raw)] += 1
            current = displays.get(key)
            if current is None or display_counts[(key, raw)] > display_counts[(key, current)]:
                displays[key] = raw
    return counts, displays


def top_words(counts, displays=None, limit=MAX_WORDS):
    displays = displays or {}
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    selected = ranked[: max(0, min(limit, MAX_WORDS))]
    return [(displays.get(word, word), count) for word, count in selected]


def filter_messages(messages, user_ids, year, channel_ids=None):
    user_ids = set(user_ids)
    channel_ids = None if channel_ids is None else set(channel_ids)
    kept = []
    for message in messages:
        if message["author_id"] not in user_ids:
            continue
        if year is not None and message["year"] != year:
            continue
        if channel_ids is not None and message.get("channel_id") not in channel_ids:
            continue
        kept.append(message)
    return kept


def _font(size):
    return ImageFont.truetype(str(FONT_PATH), size)


def _text_size(draw, text, font):
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    return right - left, bottom - top, left, top


def _overlaps(box, placed, pad=6):
    x0, y0, x1, y1 = box
    for px0, py0, px1, py1 in placed:
        if not (x1 + pad < px0 or x0 - pad > px1 or y1 + pad < py0 or y0 - pad > py1):
            return True
    return False


def _word_sprite(text, font, color, vertical):
    dummy = Image.new("RGBA", (1, 1))
    draw = ImageDraw.Draw(dummy)
    left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
    width, height = max(1, right - left), max(1, bottom - top)
    sprite = Image.new("RGBA", (width + 2, height + 2), (0, 0, 0, 0))
    ImageDraw.Draw(sprite).text((1 - left, 1 - top), text, font=font, fill=color + (255,))
    if vertical:
        sprite = sprite.rotate(90, expand=True)
    return sprite


def render_wordcloud(words, *, seed=1):
    """Sűrű, fekete hátterű felhő. Legfeljebb MAX_WORDS szó kerül a képre."""
    chosen = list(words)[:MAX_WORDS]
    if not chosen:
        raise WordcloudError("Ezekből az üzenetekből nem jött ki értékelhető szó.")

    image = Image.new("RGB", (IMAGE_WIDTH, IMAGE_HEIGHT), "black")
    rng = random.Random(seed)
    max_count = max(count for _, count in chosen)
    min_count = min(count for _, count in chosen)
    placed_boxes = []
    drawn = []
    occupancy = set()
    cell = 3

    def mark(box):
        x0, y0, x1, y1 = box
        for gx in range(x0 // cell, x1 // cell + 1):
            for gy in range(y0 // cell, y1 // cell + 1):
                occupancy.add((gx, gy))

    def free(box):
        x0, y0, x1, y1 = box
        for gx in range(x0 // cell, x1 // cell + 1):
            for gy in range(y0 // cell, y1 // cell + 1):
                if (gx, gy) in occupancy:
                    return False
        return True

    for index, (text, count) in enumerate(chosen):
        if max_count == min_count:
            size = 42
        else:
            weight = (count - min_count) / (max_count - min_count)
            size = int(12 + (weight ** 0.72) * 118)
        color = word_color(index, len(chosen))
        vertical = rng.random() < 0.34
        placed = False
        for shrink in range(0, 16, 2):
            font = _font(max(11, size - shrink))
            sprite = _word_sprite(text, font, color, vertical)
            width, height = sprite.size
            if width >= IMAGE_WIDTH - 4 or height >= IMAGE_HEIGHT - 4:
                vertical = not vertical
                sprite = _word_sprite(text, font, color, vertical)
                width, height = sprite.size
                if width >= IMAGE_WIDTH - 4 or height >= IMAGE_HEIGHT - 4:
                    continue
            cx, cy = IMAGE_WIDTH / 2, IMAGE_HEIGHT / 2
            angle = rng.random() * math.tau
            radius = 0.0
            candidates = []
            for _ in range(1800):
                candidates.append((
                    int(cx + math.cos(angle) * radius - width / 2),
                    int(cy + math.sin(angle) * radius * 0.78 - height / 2),
                ))
                angle += 0.33
                radius += 0.9
            step = 8 if size < 28 else 14
            for y in range(1, IMAGE_HEIGHT - height, step):
                for x in range(1, IMAGE_WIDTH - width, step):
                    candidates.append((x, y))
            for x, y in candidates:
                box = (x, y, x + width, y + height)
                if (1 <= x and 1 <= y and x + width <= IMAGE_WIDTH - 1
                        and y + height <= IMAGE_HEIGHT - 1
                        and free(box) and not _overlaps(box, placed_boxes, pad=1)):
                    image.paste(sprite, (x, y), sprite)
                    placed_boxes.append(box)
                    mark(box)
                    drawn.append(text)
                    placed = True
                    break
            if placed:
                break
            vertical = not vertical
        if not placed:
            continue

    if not drawn:
        raise WordcloudError("A szófelhőt most nem sikerült kirajzolni.")

    bbox = image.getbbox()
    if bbox:
        cropped = image.crop(bbox)
        image = cropped.resize((IMAGE_WIDTH, IMAGE_HEIGHT), Image.Resampling.BICUBIC)

    buffer = BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    buffer.seek(0)
    return buffer, drawn


class WordIndex:
    def __init__(self, path=Path("usr/wordcloud.sqlite3")):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with closing(self.connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS indexed_messages (
                    id INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    author_id INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    year INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS indexed_messages_lookup
                    ON indexed_messages(guild_id, author_id, year);
                CREATE TABLE IF NOT EXISTS word_counts (
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    author_id INTEGER NOT NULL,
                    year INTEGER NOT NULL,
                    word TEXT NOT NULL,
                    display TEXT NOT NULL,
                    count INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, channel_id, author_id, year, word)
                );
                CREATE TABLE IF NOT EXISTS channel_sync (
                    channel_id INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    newest_id INTEGER,
                    oldest_id INTEGER,
                    backfill_done INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS channel_parent (
                    channel_id INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    parent_id INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wordcloud_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    target_channel_id INTEGER NOT NULL,
                    user_ids TEXT NOT NULL,
                    year INTEGER,
                    requester_id INTEGER NOT NULL,
                    partial INTEGER NOT NULL DEFAULT 0
                );
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(channel_sync)")}
            if "oldest_id" not in columns:
                db.execute("ALTER TABLE channel_sync ADD COLUMN oldest_id INTEGER")
            count_cols = {row[1] for row in db.execute("PRAGMA table_info(word_counts)")}
            if "channel_id" not in count_cols:
                # A régi, szerverszintű számlálókból nem lehet csatornára bontani.
                db.execute("DROP TABLE word_counts")
                db.execute("DELETE FROM indexed_messages")
                db.execute("UPDATE channel_sync SET backfill_done = 0, oldest_id = NULL, newest_id = NULL")
                db.execute("""
                    CREATE TABLE word_counts (
                        guild_id INTEGER NOT NULL,
                        channel_id INTEGER NOT NULL,
                        author_id INTEGER NOT NULL,
                        year INTEGER NOT NULL,
                        word TEXT NOT NULL,
                        display TEXT NOT NULL,
                        count INTEGER NOT NULL,
                        PRIMARY KEY (guild_id, channel_id, author_id, year, word)
                    )
                """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def channel_state(self, channel_id):
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT newest_id, oldest_id, backfill_done FROM channel_sync WHERE channel_id = ?",
                (channel_id,),
            ).fetchone()
        if row is None:
            return None, None, False
        oldest = row["oldest_id"] if "oldest_id" in row.keys() else None
        return row["newest_id"], oldest, bool(row["backfill_done"])

    def mark_channel(self, guild_id, channel_id, newest_id, backfill_done, oldest_id=None):
        with self._lock, closing(self.connect()) as db, db:
            current = db.execute(
                "SELECT newest_id, oldest_id, backfill_done FROM channel_sync WHERE channel_id = ?",
                (channel_id,),
            ).fetchone()
            previous_newest = current["newest_id"] if current else None
            previous_oldest = current["oldest_id"] if current else None
            previous_done = bool(current["backfill_done"]) if current else False
            merged_newest = newest_id
            if previous_newest and newest_id:
                merged_newest = max(previous_newest, newest_id)
            elif previous_newest:
                merged_newest = previous_newest
            merged_oldest = oldest_id
            if previous_oldest and oldest_id:
                merged_oldest = min(previous_oldest, oldest_id)
            elif previous_oldest:
                merged_oldest = previous_oldest
            db.execute(
                """
                INSERT INTO channel_sync(channel_id, guild_id, newest_id, oldest_id, backfill_done)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    guild_id = excluded.guild_id,
                    newest_id = excluded.newest_id,
                    oldest_id = excluded.oldest_id,
                    backfill_done = excluded.backfill_done
                """,
                (channel_id, guild_id, merged_newest, merged_oldest, int(backfill_done or previous_done)),
            )

    def ingest_batch(self, rows):
        """Sorok: (id, guild_id, channel_id, author_id, created_at, year, content, is_bot)."""
        if not rows:
            return 0
        inserted = 0
        with self._lock, closing(self.connect()) as db, db:
            for message_id, guild_id, channel_id, author_id, created_at, year, content, is_bot in rows:
                if is_bot or not content:
                    continue
                cursor = db.execute(
                    """
                    INSERT OR IGNORE INTO indexed_messages
                    (id, guild_id, channel_id, author_id, created_at, year)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (message_id, guild_id, channel_id, author_id, int(created_at), year),
                )
                if cursor.rowcount != 1:
                    continue
                inserted += 1
                counts, displays = count_words([content])
                for word, count in counts.items():
                    db.execute(
                        """
                        INSERT INTO word_counts(guild_id, channel_id, author_id, year, word, display, count)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(guild_id, channel_id, author_id, year, word) DO UPDATE SET
                            count = count + excluded.count
                        """,
                        (guild_id, channel_id, author_id, year, word, displays[word], count),
                    )
        return inserted

    def remember_channel(self, guild_id, channel_id, parent_id):
        with self._lock, closing(self.connect()) as db, db:
            db.execute(
                """
                INSERT INTO channel_parent(channel_id, guild_id, parent_id)
                VALUES (?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    guild_id = excluded.guild_id,
                    parent_id = excluded.parent_id
                """,
                (channel_id, guild_id, parent_id),
            )

    def scope_channel_ids(self, guild_id, target_channel_id):
        ids = {int(target_channel_id)}
        with closing(self.connect()) as db:
            for row in db.execute(
                "SELECT channel_id FROM channel_parent WHERE guild_id = ? AND parent_id = ?",
                (guild_id, target_channel_id),
            ):
                ids.add(row["channel_id"])
        return tuple(sorted(ids))

    def create_job(self, guild_id, target_channel_id, user_ids, year, requester_id):
        with self._lock, closing(self.connect()) as db, db:
            cursor = db.execute(
                """
                INSERT INTO wordcloud_jobs
                (guild_id, target_channel_id, user_ids, year, requester_id, partial)
                VALUES (?, ?, ?, ?, ?, 0)
                """,
                (guild_id, target_channel_id, ",".join(str(user_id) for user_id in user_ids), year, requester_id),
            )
            return cursor.lastrowid

    def get_job(self, job_id):
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM wordcloud_jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"],
            "guild_id": row["guild_id"],
            "target_channel_id": row["target_channel_id"],
            "user_ids": tuple(int(part) for part in row["user_ids"].split(",") if part),
            "year": row["year"],
            "requester_id": row["requester_id"],
            "partial": bool(row["partial"]),
        }

    def set_job_partial(self, job_id, partial):
        with self._lock, closing(self.connect()) as db, db:
            db.execute(
                "UPDATE wordcloud_jobs SET partial = ? WHERE id = ?",
                (int(bool(partial)), job_id),
            )

    def query_counts(self, guild_id, user_ids, year, channel_ids=None):
        if not user_ids:
            return Counter(), {}
        placeholders = ",".join("?" for _ in user_ids)
        params = [guild_id, *user_ids]
        year_clause = ""
        if year is not None:
            year_clause = " AND year = ?"
            params.append(year)
        channel_clause = ""
        if channel_ids:
            channel_clause = " AND channel_id IN (" + ",".join("?" for _ in channel_ids) + ")"
            params.extend(channel_ids)
        sql = f"""
            SELECT word, display, SUM(count) AS total
            FROM word_counts
            WHERE guild_id = ? AND author_id IN ({placeholders}){year_clause}{channel_clause}
            GROUP BY word
        """
        counts = Counter()
        displays = {}
        with closing(self.connect()) as db:
            for row in db.execute(sql, params):
                counts[row["word"]] = row["total"]
                displays[row["word"]] = row["display"]
        return counts, displays

    def message_count(self, guild_id, user_ids, year, channel_ids=None):
        if not user_ids:
            return 0
        placeholders = ",".join("?" for _ in user_ids)
        params = [guild_id, *user_ids]
        year_clause = ""
        if year is not None:
            year_clause = " AND year = ?"
            params.append(year)
        channel_clause = ""
        if channel_ids:
            channel_clause = " AND channel_id IN (" + ",".join("?" for _ in channel_ids) + ")"
            params.extend(channel_ids)
        sql = f"""
            SELECT COUNT(*) AS n FROM indexed_messages
            WHERE guild_id = ? AND author_id IN ({placeholders}){year_clause}{channel_clause}
        """
        with closing(self.connect()) as db:
            return db.execute(sql, params).fetchone()["n"]


BAR_WIDTH = 13
BAR_FULL = "█"
BAR_PART = "▒"
BAR_EMPTY = "░"


def clamp_percent(value):
    return max(0, min(100, int(value)))


def render_status_bar(percent, width=BAR_WIDTH):
    """Szöveges sáv: tele █, részleges ▒, üres ░, mellette a százalék."""
    percent = clamp_percent(percent)
    if width < 1:
        raise ValueError("width")
    if percent >= 100:
        bar = BAR_FULL * width
    elif percent <= 0:
        bar = BAR_EMPTY * width
    else:
        filled = percent / 100 * width
        full = int(filled)
        frac = filled - full
        chars = [BAR_FULL] * full
        if full < width:
            chars.append(BAR_PART if frac >= 0.2 else BAR_EMPTY)
            chars.extend([BAR_EMPTY] * (width - len(chars)))
        bar = "".join(chars[:width])
    return f"{bar} {percent}%"


def channel_scan_progress(fetched, *, done=False, last_page_full=False):
    if done:
        return 1.0
    if fetched <= 0:
        return 0.0
    estimate = fetched + (100 if last_page_full else 0)
    return min(0.99, fetched / estimate)


def overall_progress(*, discovery_done, discovery_total, channel_progress, rendering=False, finished=False):
    """Teljes keresés százaléka.

    0–10%: csatornák és threadek felderítése.
    10–95%: a beolvasandó csatornák átlagos készültsége. Egy kész csatorna 1,
    egy folyamatban lévő a lekért üzenetek / becsült üzenetek (ha az utolsó
    oldal tele volt, +100, mert a Discord max. 100-at ad).
    95–99%: rajzolás. 100% csak a kész válasznál.
    """
    if finished:
        return 100
    if discovery_total <= 0:
        discovery = 1.0
    else:
        discovery = max(0.0, min(1.0, discovery_done / discovery_total))
    if discovery < 1.0:
        return clamp_percent(10 * discovery)
    if channel_progress:
        scan = sum(channel_progress) / len(channel_progress)
    else:
        scan = 1.0
    scan = max(0.0, min(1.0, scan))
    percent = 10 + 85 * scan
    if rendering:
        percent = max(percent, 95)
    return clamp_percent(min(99, percent))


def query_and_render(store, guild_id, user_ids, year, channel_ids=None):
    counts, displays = store.query_counts(guild_id, user_ids, year, channel_ids)
    words = top_words(counts, displays, MAX_WORDS)
    message_count = store.message_count(guild_id, user_ids, year, channel_ids)
    if message_count == 0:
        raise WordcloudError("Nem találtam üzenetet ezektől a userektől ebben az időszakban.")
    if not words:
        raise WordcloudError("Találtam üzeneteket, de értékelhető szó nem maradt belőlük.")
    buffer, drawn = render_wordcloud(words, seed=guild_id or 1)
    return buffer, drawn, message_count
