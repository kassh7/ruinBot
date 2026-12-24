"""Server Wrapped: deterministic statistics from a bounded Discord history scan."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
import heapq
import re
import unicodedata
from urllib.parse import urlsplit

from PIL import Image, ImageDraw, ImageFont

from utils.wordcloud import (BUDAPEST, FONT_PATH, STRIP_RE, WORD_RE,
                             MIN_WORD_LEN, MAX_WORD_LEN, top_words, render_wordcloud)
from utils.wrapped_stopwords import is_wrapped_stopword


URL = re.compile(r"https?://[^\s<>]+", re.I)
CUSTOM_EMOJI = re.compile(r"<a?:([A-Za-z0-9_]{2,32}(?:~\d{1,10})?):(\d{1,20})>")
# Unicode emoji are approximated without introducing a Unicode-data dependency.
_EMOJI_BASE = r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u00A9\u00AE\u203C\u2049\u2122\u2139]"
_EMOJI_PART = _EMOJI_BASE + r"\uFE0F?[\U0001F3FB-\U0001F3FF]?"
UNICODE_EMOJI = re.compile(
    r"[\U0001F1E6-\U0001F1FF]{2}|[0-9#*]\uFE0F?\u20E3|" +
    _EMOJI_PART + r"(?:\u200D" + _EMOJI_PART + r")*"
)
MONTHS = ("jan", "feb", "márc", "ápr", "máj", "jún", "júl", "aug", "szept", "okt", "nov", "dec")
DAYS = ("H", "K", "Sze", "Cs", "P", "Szo", "V")
MAX_PHRASE_KEYS = 100_000
MAX_HALL_CANDIDATES = 150
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".heic")


@dataclass(frozen=True)
class Sample:
    id: int
    author: int
    channel: int
    created: datetime
    text: str = ""
    reactions: tuple = ()
    attachments: tuple = ()  # (filename, content_type)
    stickers: tuple = ()
    reply_to: int | None = None
    bot: bool = False
    parent: int | None = None


def year_window(year, now):
    """Previous calendar year through requested year's end (or snapshot time)."""
    return (
        datetime(year - 1, 1, 1, tzinfo=BUDAPEST),
        datetime(year, 1, 1, tzinfo=BUDAPEST),
        min(datetime(year + 1, 1, 1, tzinfo=BUDAPEST), now.astimezone(BUDAPEST)),
    )


def ranked(counter, limit=5):
    return sorted(counter.items(), key=lambda pair: (-pair[1], pair[0]))[:limit]


def gif_key(url):
    """Only recognize actual GIF links/known GIF sites; discard query tokens."""
    try:
        parts = urlsplit(url.rstrip(".,;:!?)]"))
        host = (parts.hostname or "").lower()
        path = parts.path
    except ValueError:
        return None
    if (path.lower().endswith(".gif") or host in {"tenor.com", "giphy.com"}
            or host.endswith((".tenor.com", ".giphy.com"))):
        return host + path
    return None


class WrappedStats:
    def __init__(self, year, now):
        self.year = year
        self.previous_start, self.start, self.end = year_window(year, now)
        self.messages = self.previous_messages = self.total_words = self.links = self.images = 0
        self.words, self.previous_words = Counter(), Counter()
        self.phrases = Counter()
        self.phrases_truncated = False
        self.month_words = defaultdict(Counter)
        self.authors, self.author_words, self.reactions_received = Counter(), Counter(), Counter()
        self.previous_authors = set()
        self.month_messages, self.previous_month_messages = Counter(), Counter()
        self.month_members = defaultdict(set)
        self.channels = Counter()
        self.channel_members = defaultdict(set)
        self.days = Counter()
        self.day_channels = defaultdict(Counter)
        self.day_first = {}
        self.hours = Counter()
        self.emojis, self.reaction_emojis, self.stickers, self.gifs = (
            Counter(), Counter(), Counter(), Counter()
        )
        # Historical Discord sticker IDs/formats for selecting an available preview.
        self.sticker_variants = defaultdict(Counter)
        self.gif_example = {}
        self.hits = []
        self.message_authors = {}
        self.reply_targets = Counter()

    def add(self, sample):
        if sample.bot:
            return
        local = sample.created.astimezone(BUDAPEST)
        if not self.previous_start <= local < self.end:
            return
        text = sample.text or ""
        # Keep a non-word separator so stripped links/mentions/emojis do not
        # create phrases from non-adjacent words.
        cleaned = unicodedata.normalize("NFKC", CUSTOM_EMOJI.sub(" / ", STRIP_RE.sub(" / ", text)))
        matches = list(WORD_RE.finditer(cleaned))
        words = [match.group().casefold() for match in matches]
        content_words = Counter(word for word in words
                                if MIN_WORD_LEN <= len(word) <= MAX_WORD_LEN
                                and not is_wrapped_stopword(word))
        if local < self.start:
            self.previous_messages += 1
            self.previous_authors.add(sample.author)
            self.previous_month_messages[local.month] += 1
            self.previous_words.update(content_words)
            return
        self.messages += 1
        self.words.update(content_words)
        self.month_words[local.month].update(content_words)
        nwords = len(matches)
        for left, right in zip(matches, matches[1:]):
            a, b = left.group().casefold(), right.group().casefold()
            if (not cleaned[left.end():right.start()].isspace()
                    or not MIN_WORD_LEN <= len(a) <= MAX_WORD_LEN
                    or not MIN_WORD_LEN <= len(b) <= MAX_WORD_LEN
                    or is_wrapped_stopword(a) or is_wrapped_stopword(b)):
                continue
            phrase = f"{a} {b}"
            if phrase in self.phrases or len(self.phrases) < MAX_PHRASE_KEYS:
                self.phrases[phrase] += 1
            else:
                self.phrases_truncated = True
        self.total_words += nwords
        self.authors[sample.author] += 1
        self.author_words[sample.author] += nwords
        self.month_messages[local.month] += 1
        self.month_members[local.month].add(sample.author)
        channel = sample.parent or sample.channel
        self.channels[channel] += 1
        self.channel_members[channel].add(sample.author)
        day = local.date()
        self.days[day] += 1
        self.day_channels[day][channel] += 1
        key = (day, channel)
        location = (sample.id, sample.channel)
        if key not in self.day_first or location < self.day_first[key]:
            self.day_first[key] = location
        self.hours[local.weekday(), local.hour] += 1
        self.message_authors[sample.id] = sample.author
        if sample.reply_to:
            self.reply_targets[sample.reply_to] += 1
        urls = URL.findall(text)
        self.links += len(urls)
        for link in urls:
            key = gif_key(link)
            if key:
                self.gifs[key] += 1
                if key not in self.gif_example or location < self.gif_example[key]:
                    self.gif_example[key] = location
        for filename, content_type in sample.attachments:
            if (content_type or "").startswith("image/") or filename.lower().endswith(IMAGE_SUFFIXES):
                self.images += 1
        self.emojis.update(match.group() for match in CUSTOM_EMOJI.finditer(text))
        self.emojis.update(UNICODE_EMOJI.findall(CUSTOM_EMOJI.sub(" ", URL.sub(" ", text))))
        for sticker in sample.stickers:
            # Keep name-only samples usable while retaining actual Discord asset IDs.
            if isinstance(sticker, tuple):
                name, sticker_id, format_type = sticker
                self.stickers[name] += 1
                self.sticker_variants[name][(sticker_id, format_type)] += 1
            else:
                self.stickers[sticker] += 1
        reaction_count = 0
        for emoji, count in sample.reactions:
            if count > 0:
                self.reaction_emojis[emoji] += count
                reaction_count += count
        self.reactions_received[sample.author] += reaction_count
        if reaction_count:
            # Keep a bounded reserve so an excluded winner can be replaced.
            hit = (reaction_count, -sample.id, sample.channel)
            if len(self.hits) < MAX_HALL_CANDIDATES:
                heapq.heappush(self.hits, hit)
            elif hit > self.hits[0]:
                heapq.heapreplace(self.hits, hit)

    def reaction_hall(self, limit=5, excluded=()):
        """Stable top ranks; retain a bounded reserve for owner review."""
        excluded=set(excluded)
        return [(count,-negative_id,channel) for count,negative_id,channel in sorted(self.hits,reverse=True)
                if -negative_id not in excluded][:limit]

    def replies_received(self):
        result = Counter()
        for target, count in self.reply_targets.items():
            author = self.message_authors.get(target)
            if author is not None:
                result[author] += count
        return result

    def trends(self, limit=5):
        """Increase in occurrences per 10,000 content words vs previous year."""
        current_total, previous_total = sum(self.words.values()), sum(self.previous_words.values())
        if not current_total or not previous_total:
            return []
        rows = []
        for word, count in self.words.items():
            if count < 10:
                continue
            current = count * 10000 / current_total
            previous = self.previous_words[word] * 10000 / previous_total
            if current > previous:
                rows.append((word, current - previous, count))
        return sorted(rows, key=lambda x: (-x[1], -x[2], x[0]))[:limit]

    def busiest_day(self):
        if not self.days:
            return None
        day, count = ranked(self.days, 1)[0]
        channel, _ = ranked(self.day_channels[day], 1)[0]
        message_id, source_channel = self.day_first[day, channel]
        return day, count, channel, message_id, source_channel

    def wordcloud(self, seed):
        if not self.words:
            return None
        return render_wordcloud(top_words(self.words), seed=seed)[0]

    def heatmap(self):
        """Small, legible weekday/hour chart, based on Budapest local time."""
        image = Image.new("RGB", (880, 330), "#151827")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(str(FONT_PATH), 19)
        small = ImageFont.truetype(str(FONT_PATH), 13)
        draw.text((24, 15), "Mikor pörög a szerver? • Budapest", font=font, fill="white")
        peak = max(self.hours.values(), default=0)
        x0, y0, cell = 72, 75, 32
        for hour in range(24):
            draw.text((x0 + hour * cell + 4, y0 - 20), f"{hour:02}", font=small, fill="#C5CBE0")
        for day in range(7):
            draw.text((28, y0 + day * cell + 7), DAYS[day], font=small, fill="white")
            for hour in range(24):
                n = self.hours[day, hour]
                weight = (n / peak) ** .55 if peak else 0
                color = tuple(int(a + (b-a)*weight) for a,b in zip((34,39,57), (232,72,214)))
                x, y = x0 + hour * cell, y0 + day * cell
                draw.rounded_rectangle((x, y, x + cell - 3, y + cell - 3), radius=4, fill=color)
        draw.text((24, 306), f"Legsötétebb: 0 • Legvilágosabb: {peak:,} üzenet", font=small, fill="#C5CBE0")
        result = BytesIO()
        image.save(result, "PNG")
        result.seek(0)
        return result
