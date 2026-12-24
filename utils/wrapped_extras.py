"""Small, opt-in Wrapped data sources; no uploaded content or external lookups."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
import json
import re
import unicodedata

from utils.wordcloud import BUDAPEST

CONFIG_PATH = Path("usr/wrapped_extras.json")
ID = re.compile(r"[0-9]{1,20}")
JOIN = re.compile(r"<@!?(\d{1,20})>\s+joined voice channel\s+<#(\d{1,20})>", re.I)
FOOTER = re.compile(r"\bID:\s*(\d{1,20})\b", re.I)


def snowflake(value):
    if isinstance(value, bool) or not ID.fullmatch(str(value)) or int(value) <= 0:
        raise ValueError("Invalid Discord ID")
    return int(value)


def load_config(path=None):
    """Ignored local file. Missing means extras are disabled."""
    path = CONFIG_PATH if path is None else Path(path)
    try:
        with path.open(encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise ValueError("Invalid Wrapped configuration")
    for key in ("voice_log", "source_channel", "screenshot_thread"):
        if key in data:
            data[key] = snowflake(data[key])
    for key in ("afk_channels", "excluded_channels"):
        data[key] = [snowflake(v) for v in data.get(key, [])]
    aliases=data.get("voice_channel_names",{})
    if not isinstance(aliases,dict):
        raise ValueError("Invalid voice channel names")
    if any(not isinstance(v,str) or not v.strip() or len(v)>100 for v in aliases.values()):
        raise ValueError("Invalid voice channel name")
    data["voice_channel_names"]={str(snowflake(k)):v.strip() for k,v in aliases.items()}
    year = data.get("year")
    if type(year) is not int or not 2016 <= year <= 9998:
        raise ValueError("Invalid year")
    games = data.get("games", {})
    if not isinstance(games, dict):
        raise ValueError("Invalid games")
    for month, titles in games.items():
        if month not in {str(i) for i in range(1,13)} or not isinstance(titles,list) or not 1<=len(titles)<=2:
            raise ValueError("Invalid games")
        if any(not isinstance(t,str) or not t.strip() or len(t)>80 for t in titles):
            raise ValueError("Invalid game title")
    art=data.get("game_art", {})
    if not isinstance(art,dict):
        raise ValueError("Invalid game art")
    for month,files in art.items():
        if month not in games or not isinstance(files,list) or len(files)!=len(games[month]):
            raise ValueError("Invalid artwork assignment")
        if any(not isinstance(f,str) or not re.fullmatch(r"[a-zA-Z0-9_-]+\.(?:jpg|jpeg|png|webp)",f,re.I) for f in files):
            raise ValueError("Artwork filenames must be local image filenames")
    for key in ("evergreen","honorable_mention","screenshot_title"):
        if key in data and (not isinstance(data[key],str) or not 1<=len(data[key])<=100):
            raise ValueError("Invalid card label")
    if "trip" in data:
        trip=data["trip"]
        if "title" in trip and (not isinstance(trip["title"],str) or len(trip["title"])>80):
            raise ValueError("Invalid trip title")
        start,end=date.fromisoformat(trip["start"]),date.fromisoformat(trip["end"])
        if start.year != year or end.year != year or start.month != end.month or end<start:
            raise ValueError("Trip must be in one calendar month")
        if type(trip["travelers"]) is not int or not 1<=trip["travelers"]<=999:
            raise ValueError("Invalid traveler count")
    return data


def excluded_ids(config):
    if not config:
        return set()
    return ({config[k] for k in ("voice_log","source_channel","screenshot_thread") if k in config}
            | set(config.get("excluded_channels",[])))


def creator_credit(content):
    """One plain handle per media post; no links, sentences, or mention syntax."""
    label = unicodedata.normalize("NFKC", content or "").strip().removeprefix("@")
    if not 1 <= len(label) <= 64 or not any(c.isalnum() for c in label):
        return None
    if not all(c.isalnum() or c in "_.-" for c in label):
        return None
    # URLs without a scheme and email-like text should never become a card label.
    if label.casefold().startswith("www.") or label.casefold().endswith((".com",".net",".org",".io")):
        return None
    return label


class CreatorStats:
    def __init__(self):
        self.counts=Counter()
        self.spellings=defaultdict(Counter)
        self.skipped=0

    def add(self, content):
        credit=creator_credit(content)
        if credit is None:
            self.skipped += 1
            return
        key=credit.casefold()
        self.counts[key]+=1
        self.spellings[key][credit]+=1

    def top(self):
        return [(sorted(self.spellings[k],key=lambda s:(-self.spellings[k][s],s))[0],n)
                for k,n in sorted(self.counts.items(), key=lambda p:(-p[1],p[0]))[:5]]


def parse_join(description, footer=""):
    match=JOIN.fullmatch((description or "").replace("**", "").strip())
    if not match:
        return None
    user,channel=map(int,match.groups())
    footer_id=FOOTER.search(footer or "")
    if footer_id and int(footer_id.group(1))!=user:
        return None
    return user,channel


class VoiceStats:
    def __init__(self, ignored=()):
        self.ignored=set(ignored)
        self.channels=Counter()
        self.member_days=defaultdict(set)
        self.days=Counter()
        self.recognized=0

    def add(self, created, description, footer=""):
        join=parse_join(description,footer)
        if join is None:
            return False
        self.recognized+=1
        user,channel=join
        if channel in self.ignored:
            return True
        day=created.astimezone(BUDAPEST).date()
        self.channels[channel]+=1
        self.member_days[user].add(day)
        self.days[day]+=1
        return True

    def top_members(self, members=None):
        return sorted(((uid,len(days)) for uid,days in self.member_days.items()
                       if members is None or uid in members),
                      key=lambda pair:(-pair[1],pair[0]))[:10]


def trip_dates(config):
    start,end=date.fromisoformat(config["start"]),date.fromisoformat(config["end"])
    first=start.replace(day=1)
    next_month=date(first.year+(first.month==12),first.month%12+1,1)
    return first,start,end,next_month


def trip_summary(counts, config, until):
    """Calendar-month before/during/after daily averages, only complete days."""
    first,start,end,next_month=trip_dates(config)
    cutoff=min(next_month,until.astimezone(BUDAPEST).date())
    days=[first+timedelta(days=i) for i in range(max(0,(cutoff-first).days))]
    groups=[[d for d in days if d<start],
            [d for d in days if start<=d<=end],
            [d for d in days if d>end]]
    averages=[sum(counts[d] for d in group)/len(group) if group else None for group in groups]
    change=(averages[1]/averages[0]-1) if averages[0] and averages[1] is not None else None
    return days,averages,change


def is_media_attachment(attachment):
    content_type=(attachment.content_type or "").lower()
    return content_type.startswith(("image/","video/")) or (
        attachment.filename.lower().endswith((".png",".jpeg",".jpg",".webp",".gif",".mp4",".webm",".mov")))


def is_still_attachment(attachment):
    return (attachment.filename.lower().endswith((".png",".jpeg",".jpg",".webp"))
            and (attachment.content_type or "").lower().startswith("image/")
            and 0 < attachment.size <= 8*1024*1024)


def approved_ids(value):
    if not value:
        return set()
    ids={snowflake(v) for v in re.split(r"[\s,]+",value.strip()) if v}
    if not 1<=len(ids)<=40:
        raise ValueError("Expected 1–40 approved message IDs")
    return ids
