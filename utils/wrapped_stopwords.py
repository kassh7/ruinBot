"""Local, accent-insensitive stopword filtering for server Wrapped only."""

from functools import lru_cache
from pathlib import Path
import re
import unicodedata

from utils.wordcloud import STOPWORDS


ROOT = Path(__file__).resolve().parents[1] / "res" / "wrapped" / "stopwords"
# Informal fillers not covered by the standard Hungarian/English lists.
CHAT_FILLERS = frozenset({
    "am", "amúgy", "asszem", "aszittem", "ja", "jaja", "aha", "jó", "ok", "oké",
    "kb", "sztem", "kicsit", "kis", "pont", "tudom", "tudod", "megy", "asd",
})
CHAT_NOISE = re.compile(r"x+d+|a+s+d+|(?:ha){2,}")


def accent_fold(word):
    return "".join(c for c in unicodedata.normalize("NFKD", word.casefold())
                   if not unicodedata.combining(c))


def _load_stopwords():
    words = STOPWORDS | CHAT_FILLERS
    for lang in ("hu", "en"):
        words = words | set((ROOT / f"stopwords-{lang}.txt").read_text(encoding="utf-8").splitlines())
    return frozenset(accent_fold(word.strip()) for word in words if word.strip())


WRAPPED_STOPWORDS = _load_stopwords()


@lru_cache(maxsize=16384)
def is_wrapped_stopword(word):
    folded = accent_fold(word)
    return folded in WRAPPED_STOPWORDS or CHAT_NOISE.fullmatch(folded) is not None
