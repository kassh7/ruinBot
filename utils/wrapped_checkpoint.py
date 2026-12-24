"""Private atomic gzip/JSON checkpoints of Wrapped aggregates (never raw messages)."""
from collections import Counter, defaultdict
from datetime import date, datetime
import gzip
import json
import os
from pathlib import Path
import tempfile

from utils.wrapped import WrappedStats

ROOT=Path("usr/wrapped_checkpoints")
VERSION=3


def encode(value):
    if isinstance(value,datetime):
        return ["datetime",value.isoformat()]
    if isinstance(value,date):
        return ["date",value.isoformat()]
    if isinstance(value,defaultdict):
        factories={Counter:"counter",set:"set"}
        return ["defaultdict",factories[value.default_factory],[[encode(k),encode(v)] for k,v in value.items()]]
    if isinstance(value,Counter):
        return ["counter",[[encode(k),encode(v)] for k,v in value.items()]]
    if isinstance(value,dict):
        return ["dict",[[encode(k),encode(v)] for k,v in value.items()]]
    if isinstance(value,(tuple,set,list)):
        return [type(value).__name__,[encode(v) for v in value]]
    if value is None or isinstance(value,(str,int,float,bool)):
        return value
    raise TypeError("Unsupported checkpoint field")


def decode(value):
    if not isinstance(value,list):
        return value
    tag=value[0]
    if tag=="date":return date.fromisoformat(value[1])
    if tag=="datetime":
        result=datetime.fromisoformat(value[1])
        if result.tzinfo is None:raise ValueError("Naive timestamp")
        return result
    if tag in {"tuple","set","list"}:
        return {"tuple":tuple,"set":set,"list":list}[tag](decode(v) for v in value[1])
    if tag in {"counter","dict","defaultdict"}:
        pairs={decode(k):decode(v) for k,v in value[-1]}
        if tag=="dict":return pairs
        if tag=="counter":return Counter(pairs)
        return defaultdict({"counter":Counter,"set":set}[value[1]],pairs)
    raise ValueError("Unsupported checkpoint tag")


def checkpoint_path(guild_id,year,root=None):
    return (ROOT if root is None else Path(root))/f"{int(guild_id)}-{int(year)}.json.gz"


def atomic_json(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    # NamedTemporaryFile creates mode 0600; atomic replacement preserves old
    # successful checkpoint across crashes or canceled/incomplete scans.
    temp_path=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as tmp:
            temp_path=Path(tmp.name)
            with gzip.open(tmp,"wt",encoding="utf-8") as fh:
                json.dump(data,fh,separators=(",",":"),ensure_ascii=False)
        os.replace(temp_path,path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return path


def save_checkpoint(guild_id,stats,channel_ids,excluded,root=None):
    data={"version":VERSION,"guild":guild_id,"year":stats.year,
          "channels":sorted(channel_ids),"excluded":sorted(excluded),
          "stats":encode(vars(stats))}
    return atomic_json(checkpoint_path(guild_id,stats.year,root),data)


def load_checkpoint(guild_id,year,now,channel_ids,excluded,root=None):
    """Reuse only when every older scanned source is still public/current."""
    path=checkpoint_path(guild_id,year,root)
    try:
        with gzip.open(path,"rt",encoding="utf-8") as fh:
            data=json.load(fh)
        if (data["version"]!=VERSION or data["guild"]!=guild_id or data["year"]!=year
                or set(data["excluded"])!=set(excluded)
                or not set(data["channels"]).issubset(channel_ids)):
            return None
        stats=WrappedStats(year,now)
        saved=decode(data["stats"])
        if set(saved)!=set(vars(stats)) or saved["year"]!=year:
            return None
        cutoff=saved["end"]
        if not stats.start <= cutoff <= stats.end:
            return None
        end=stats.end
        vars(stats).update(saved)
        stats.end=end
        return stats,set(data["channels"]),cutoff
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError,OverflowError):
        return None


def extra_path(guild_id,year,root=None):
    return (ROOT if root is None else Path(root))/f"{int(guild_id)}-{int(year)}-extras.json.gz"


def config_key(config):
    import hashlib
    return hashlib.sha256(json.dumps(config,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def save_extra_checkpoint(guild_id,config,cutoff,trip_ids,voice,creators,chat_days,root=None):
    data={"version":VERSION,"guild":guild_id,"key":config_key(config),
          "cutoff":encode(cutoff),"trip_ids":sorted(trip_ids),
          "voice":encode(vars(voice)) if voice is not None else None,
          "creators":encode(vars(creators)) if creators is not None else None,
          "chat_days":encode(chat_days)}
    return atomic_json(extra_path(guild_id,config["year"],root),data)


def load_extra_checkpoint(guild_id,config,end,trip_ids,root=None):
    from utils.wrapped_extras import VoiceStats, CreatorStats
    from utils.wordcloud import BUDAPEST
    try:
        with gzip.open(extra_path(guild_id,config["year"],root),"rt",encoding="utf-8") as file:
            data=json.load(file)
        if (data["version"]!=VERSION or data["guild"]!=guild_id or data["key"]!=config_key(config)
                or not set(data["trip_ids"]).issubset(trip_ids)):
            return None
        cutoff=decode(data["cutoff"])
        if not datetime(config["year"],1,1,tzinfo=BUDAPEST)<=cutoff<=end:
            return None
        def obj(klass,key):
            if data[key] is None:return None
            val=klass()
            saved=decode(data[key])
            if set(saved)!=set(vars(val)):raise ValueError("Invalid cached fields")
            vars(val).update(saved)
            return val
        return obj(VoiceStats,"voice"),obj(CreatorStats,"creators"),decode(data["chat_days"]),set(data["trip_ids"]),cutoff
    except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError,OverflowError):
        return None
