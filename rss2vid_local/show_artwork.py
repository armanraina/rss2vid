"""The library header follows the show choice, never an episode override."""
import json
import logging
import re
from http.client import HTTPException

from .audio import show_key
from .models import file_hash,identifier
from .production import layers
from .profiles import _read,profile_dir


def _cover_path(directory):
    manifest = directory/"cover-colors.json"
    if not manifest.is_file():
        return None
    if manifest.stat().st_size>4096:
        raise ValueError("Cached RSS icon metadata is invalid")
    metadata = json.loads(manifest.read_text(encoding="utf-8"))
    name = metadata.get("file","") if isinstance(metadata,dict) else ""
    if not isinstance(name,str) or not re.fullmatch(r"cover-[a-f0-9]{64}\.png",name):
        raise ValueError("Cached RSS icon metadata is invalid")
    path = directory/name
    return path if path.is_file() else None


def artwork_path(store,db,feed):
    profile = _read(db,feed)
    mode = layers(db,feed)["values"]["icon_mode"]
    if mode=="none" or not profile["rights_confirmed"]:
        return None
    directory = profile_dir(store,feed)
    logo = (profile.get("brand") or {}).get("logo","")
    if mode=="custom":
        if not isinstance(logo,str) or not re.fullmatch(r"[a-f0-9]{64}\.png",logo):
            return None
        path = directory/"assets"/logo
        return path if path.is_file() else None
    cached = _cover_path(directory)
    if cached:
        return cached
    if profile.get("icon_mode")=="auto" and isinstance(logo,str) and re.fullmatch(r"[a-f0-9]{64}\.png",logo):
        path = directory/"assets"/logo
        if path.is_file():
            return path
    # Older shows kept their RSS cover cache beside a job, before library_feeds existed.
    for row in db.execute("SELECT id,json_extract(data,'$.episode.feed') AS feed FROM jobs ORDER BY rowid DESC"):
        if show_key(row["feed"])==show_key(feed):
            cached = _cover_path(store.root/"jobs"/row["id"])
            if cached:
                return cached
    return None


def artwork_info(store,db,feed):
    try:
        path = artwork_path(store,db,feed)
        return {"has_artwork":bool(path),"artwork_key":path.name if path else "","artwork_notice":""}
    except (OSError,ValueError) as error:
        logging.getLogger(__name__).warning("Optional podcast icon cache unavailable: %s",error)
        return {"has_artwork":False,"artwork_key":"","artwork_notice":f"Podcast icon unavailable: {error}"}


def resolve_artwork(store,feed,*,refresh=False):
    from .cover import save_cover
    from .intake import stream_download
    with store.connection() as db:
        key = show_key(feed)
        row = db.execute("SELECT artwork FROM library_feeds WHERE feed=?",(key,)).fetchone()
        episodes = db.execute("SELECT feed,json_extract(data,'$.artwork') AS artwork FROM episode_catalog "
                              "UNION ALL SELECT json_extract(data,'$.episode.feed'),"
                              "json_extract(data,'$.episode.artwork') FROM jobs").fetchall()
        matching = [item for item in episodes if show_key(item["feed"])==key]
        if not row and not matching:
            raise KeyError("Choose a saved podcast before resolving its icon")
        info = artwork_info(store,db,feed)
        mode = layers(db,feed)["values"]["icon_mode"]
        if mode!="auto" or not _read(db,feed)["rights_confirmed"] or info["has_artwork"] and not refresh:
            return info
        url = row["artwork"] if row else next((item["artwork"] for item in matching if item["artwork"]),"")
    if not url:
        return {**info,"artwork_notice":"No saved RSS channel icon is available. Refresh RSS to look again."}
    directory = profile_dir(store,feed)
    directory.mkdir(parents=True,exist_ok=True)
    temporary = directory/f"feed-icon-{identifier()}.partial"
    try:
        stream_download(url,temporary,10*1024*1024,60)
        save_cover(directory,temporary.read_bytes())
    except (OSError,ValueError,HTTPException) as error:
        logging.getLogger(__name__).warning("Optional RSS header icon unavailable: %s",error)
        return {**info,"artwork_notice":f"RSS icon unavailable: {error}"}
    finally:
        temporary.unlink(missing_ok=True)
    with store.connection() as db:
        return artwork_info(store,db,feed)


def artwork_bytes(store,feed):
    from .cover import cover_image
    with store.connection() as db:
        path = artwork_path(store,db,feed)
    if not path:
        raise KeyError("No selected podcast icon is available")
    if path.stat().st_size>10*1024*1024:
        raise ValueError("Podcast icon exceeds 10 MiB")
    expected = path.stem.removeprefix("cover-")
    if file_hash(path)!=expected:
        raise ValueError("Podcast icon is missing or changed; refresh or replace it")
    data = path.read_bytes()
    cover_image(data)
    return data
