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
MAX_WORDS = 20  # a referenciafelhő ennyi szót mutat
MAX_USERS = 10
MIN_YEAR = 2025
MIN_WORD_LEN = 3
MAX_WORD_LEN = 32
IMAGE_WIDTH = 1100
IMAGE_HEIGHT = 560
FONT_PATH = Path(__file__).resolve().parents[1] / "res" / "DejaVuSans-Bold.ttf"

MENTION = re.compile(r"<@!?([0-9]{1,19})>")
ROLE_OR_EVERYONE = re.compile(r"<@&[0-9]{1,19}>|@everyone|@here", re.IGNORECASE)
STRIP_RE = re.compile(
    r"https?://\S+|www\.\S+|<a?:\w+:\d+>|<[@#][!&]?\d+>|<:\w+:\d+>",
    re.IGNORECASE,
)
WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)

# Discordos töltelék + gyakori magyar/angol kötőszó, hogy ne ezek uralják a felhőt.
STOPWORDS = frozenset({
    "a", "az", "egy", "és", "s", "hogy", "nem", "is", "de", "meg", "már", "még",
    "csak", "vagy", "mint", "ha", "el", "fel", "le", "ki", "be", "rá", "ezt",
    "azt", "én", "te", "ő", "mi", "ti", "ők", "van", "volt", "lesz", "vagyok",
    "ez", "itt", "ott", "mert", "hát", "na", "jó", "igen", "kell", "lehet",
    "ami", "aki", "amikor", "akkor", "így", "úgy", "nagyon", "sok", "minden",
    "sem", "se", "lenne", "lett", "ide", "oda", "után", "előtt", "között",
    "alatt", "nélkül", "miatt", "szerint", "valamint", "illetve", "volna",
    "voltak", "leszek", "leszel", "vagyunk", "vagytok", "vannak", "voltunk",
    "nekem", "neked", "neki", "nekünk", "nektek", "nekik", "engem", "téged",
    "minket", "titeket", "őket", "enyém", "tied", "övé", "magam", "magad",
    "maga", "arra", "erre", "abból", "ebből", "ahol", "amit", "akit", "akié",
    "bár", "pedig", "tehát", "azért", "ezért", "viszont", "persze", "amúgy",
    "mondjuk", "szóval", "ugye", "asszem", "szerintem", "szerinted", "valami",
    "valaki", "semmi", "senki", "olyan", "ilyen", "olyan", "ilyenkor",
    "most", "majd", "már", "mégis", "újra", "megint", "mindig", "soha",
    "igen", "nem", "oké", "oke", "oké", "oke", "köszi", "koszi", "szia",
    "hello", "helló", "hali", "csá", "csa", "lol", "xd", "xdd", "xddd",
    "www", "hhh", "hah", "haha", "hahaha", "the", "and", "for", "that",
    "this", "with", "from", "are", "was", "were", "have", "has", "had",
    "you", "your", "not", "but", "they", "their", "what", "when", "which",
    "will", "would", "can", "could", "should", "about", "into", "than",
    "then", "them", "these", "those", "been", "being", "just", "like",
    "also", "some", "more", "very", "over", "such", "its", "it's",
})

PALETTE = (
    (156, 42, 128),    # magenta, a nagy szavaknak
    (176, 48, 140),
    (132, 46, 138),    # lila
    (232, 214, 96),    # halványsárga
    (242, 224, 120),
    (232, 122, 98),    # lazac
    (224, 112, 88),
    (214, 96, 78),     # korall
    (36, 40, 92),      # sötét navy
    (48, 44, 110),     # indigó
)


def word_color(index, total):
    if index < max(2, total // 5):
        return PALETTE[index % 3]
    return PALETTE[3 + (index % (len(PALETTE) - 3))]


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


def filter_messages(messages, user_ids, year):
    user_ids = set(user_ids)
    kept = []
    for message in messages:
        if message["author_id"] not in user_ids:
            continue
        if year is not None and message["year"] != year:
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


def render_wordcloud(words, *, seed=1):
    """Kirajzolja a (szó, gyakoriság) párokat. Legfeljebb MAX_WORDS szó kerül a képre."""
    chosen = list(words)[:MAX_WORDS]
    if not chosen:
        raise WordcloudError("Ezekből az üzenetekből nem jött ki értékelhető szó.")

    image = Image.new("RGB", (IMAGE_WIDTH, IMAGE_HEIGHT), "white")
    draw = ImageDraw.Draw(image)
    rng = random.Random(seed)
    max_count = max(count for _, count in chosen)
    min_count = min(count for _, count in chosen)
    placed_boxes = []
    drawn = []

    for index, (text, count) in enumerate(chosen):
        if max_count == min_count:
            size = 64
        else:
            weight = (count - min_count) / (max_count - min_count)
            size = int(22 + weight * 78)
        color = word_color(index, len(chosen))
        placed = False
        for shrink in range(0, 18, 2):
            font = _font(max(16, size - shrink))
            width, height, left, top = _text_size(draw, text, font)
            if width >= IMAGE_WIDTH - 20 or height >= IMAGE_HEIGHT - 20:
                continue
            cx, cy = IMAGE_WIDTH / 2, IMAGE_HEIGHT / 2
            angle = rng.random() * math.tau
            radius = 0.0
            for _ in range(1600):
                x = int(cx + math.cos(angle) * radius - width / 2)
                y = int(cy + math.sin(angle) * radius * 0.58 - height / 2)
                box = (x, y, x + width, y + height)
                if (10 <= x and 10 <= y and x + width <= IMAGE_WIDTH - 10
                        and y + height <= IMAGE_HEIGHT - 10
                        and not _overlaps(box, placed_boxes, pad=3)):
                    draw.text((x - left, y - top), text, font=font, fill=color)
                    placed_boxes.append(box)
                    drawn.append(text)
                    placed = True
                    break
                angle += 0.28
                radius += 0.72
            if placed:
                break
        if not placed:
            continue

    if not drawn:
        raise WordcloudError("A szófelhőt most nem sikerült kirajzolni.")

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
                    author_id INTEGER NOT NULL,
                    year INTEGER NOT NULL,
                    word TEXT NOT NULL,
                    display TEXT NOT NULL,
                    count INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, author_id, year, word)
                );
                CREATE TABLE IF NOT EXISTS channel_sync (
                    channel_id INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    newest_id INTEGER,
                    oldest_id INTEGER,
                    backfill_done INTEGER NOT NULL DEFAULT 0
                );
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(channel_sync)")}
            if "oldest_id" not in columns:
                db.execute("ALTER TABLE channel_sync ADD COLUMN oldest_id INTEGER")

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
                        INSERT INTO word_counts(guild_id, author_id, year, word, display, count)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(guild_id, author_id, year, word) DO UPDATE SET
                            count = count + excluded.count
                        """,
                        (guild_id, author_id, year, word, displays[word], count),
                    )
        return inserted

    def query_counts(self, guild_id, user_ids, year):
        if not user_ids:
            return Counter(), {}
        placeholders = ",".join("?" for _ in user_ids)
        params = [guild_id, *user_ids]
        year_clause = ""
        if year is not None:
            year_clause = " AND year = ?"
            params.append(year)
        sql = f"""
            SELECT word, display, SUM(count) AS total
            FROM word_counts
            WHERE guild_id = ? AND author_id IN ({placeholders}){year_clause}
            GROUP BY word
        """
        counts = Counter()
        displays = {}
        with closing(self.connect()) as db:
            for row in db.execute(sql, params):
                counts[row["word"]] = row["total"]
                displays[row["word"]] = row["display"]
        return counts, displays

    def message_count(self, guild_id, user_ids, year):
        if not user_ids:
            return 0
        placeholders = ",".join("?" for _ in user_ids)
        params = [guild_id, *user_ids]
        year_clause = ""
        if year is not None:
            year_clause = " AND year = ?"
            params.append(year)
        sql = f"""
            SELECT COUNT(*) AS n FROM indexed_messages
            WHERE guild_id = ? AND author_id IN ({placeholders}){year_clause}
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


def query_and_render(store, guild_id, user_ids, year):
    counts, displays = store.query_counts(guild_id, user_ids, year)
    words = top_words(counts, displays, MAX_WORDS)
    message_count = store.message_count(guild_id, user_ids, year)
    if message_count == 0:
        raise WordcloudError("Nem találtam üzenetet ezektől a userektől ebben az időszakban.")
    if not words:
        raise WordcloudError("Találtam üzeneteket, de értékelhető szó nem maradt belőlük.")
    buffer, drawn = render_wordcloud(words, seed=guild_id or 1)
    return buffer, drawn, message_count
