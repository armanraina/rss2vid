import json
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from .audio import SHOW_FEED, show_key
from .models import digest, podcast_episode_number
from .store import Conflict


def publication(value):
    if not isinstance(value,str) or not value.strip():
        return None,None
    try:
        parsed = parsedate_to_datetime(value)
    except (ValueError,TypeError,IndexError):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z","+00:00"))
        except ValueError:
            return None,None
    date = parsed.date().isoformat()
    instant = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return date,(instant-datetime(1970,1,1,tzinfo=timezone.utc)).total_seconds()


def header(episode):
    number = podcast_episode_number(episode.get("episode_number"))
    number_text = f"Episode {number}" if number else "Episode number unavailable"
    date = episode.get("publication_date")
    try:
        parsed = datetime.strptime(date,"%Y-%m-%d") if isinstance(date,str) else None
    except ValueError:
        parsed = None
    months = ("Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec")
    date_text = f"{months[parsed.month-1]} {parsed.day}, {parsed.year}" if parsed else "Date unavailable"
    return number_text+" \u00b7 "+date_text


def _aliases(episode):
    guid = episode.get("guid")
    if isinstance(guid,str) and guid:
        yield "guid",guid
    enclosures = episode.get("enclosures",[])
    enclosures = enclosures if isinstance(enclosures,list) else []
    urls = [episode.get("url","")] + [item.get("url","") for item in enclosures if isinstance(item,dict)]
    urls = {url for url in urls if isinstance(url,str)}
    for url in sorted(urls-{""}):
        yield "url",url


def _find(db,feed,episode):
    aliases = list(_aliases(episode))
    for kind in ("guid","url"):
        identities = set()
        for alias_kind,value in aliases:
            if alias_kind == kind:
                identities.update(row["identity"] for row in db.execute(
                    "SELECT identity FROM episode_aliases WHERE feed=? AND kind=? AND value=?",
                    (feed,kind,value)))
        if identities:
            if len(identities) != 1:
                return None
            row = db.execute("SELECT * FROM episode_catalog WHERE feed=? AND identity=?",
                             (feed,next(iter(identities)))).fetchone()
            existing_guid = json.loads(row["data"]).get("guid")
            if kind == "url" and episode.get("guid") and existing_guid and episode["guid"] != existing_guid:
                return None
            return row
    return None


def _default_offset(feed):
    return 2 if show_key(feed) == SHOW_FEED else 0


def episode_identity(db, episode):
    """Catalog identity scoped to show_key(feed), including for not-yet-catalogued jobs."""
    row = _find(db, show_key(episode["feed"]), episode)
    if row:
        return row["identity"]
    first = next(_aliases(episode), None)
    return digest(first or ["unidentified", episode.get("title"), episode.get("date")])


def existing_job(db, episode):
    direct = db.execute("SELECT id FROM jobs WHERE identity=?",
                        (digest([episode["feed"], episode.get("guid") or episode["url"]]),)).fetchone()
    if direct:
        return direct["id"]
    feed = show_key(episode["feed"])
    key = episode_identity(db, episode)
    # Look up old raw-key jobs using the known catalog aliases, not their transcript/history blobs.
    aliases = {a for _, a in _aliases(episode)}
    aliases.update(r[0] for r in db.execute("SELECT value FROM episode_aliases WHERE feed=? AND identity=?",
                                           (feed, key)))
    raw_feeds = [r[0] for r in db.execute("SELECT DISTINCT json_extract(data,'$.episode.feed') FROM jobs")
                 if show_key(r[0]) == feed]
    for raw in raw_feeds:
        for alias in aliases:
            row = db.execute("SELECT id,json_extract(data,'$.episode') ep FROM jobs WHERE identity=?",
                             (digest([raw, alias]),)).fetchone()
            if row and episode_identity(db, json.loads(row["ep"])) == key:
                return row["id"]
    return None


def _numbered(episode,ordinal,offset):
    value = dict(episode)
    value.pop("metadata_notice",None)
    publisher = podcast_episode_number(value.get("publisher_episode_number",
        value.get("episode_number") if value.get("episode_number_source") != "local" else None))
    number = publisher or (podcast_episode_number(ordinal+offset) if ordinal is not None else None)
    value.update(publisher_episode_number=publisher,local_episode_number=ordinal,
                 episode_number=number,
                 episode_number_source="publisher" if publisher else "local" if ordinal is not None else None,
                 publication_date=publication(value.get("date",""))[0])
    value["episode_header"] = header(value)
    return value


def remember(store,url,result):
    feed = show_key(url)
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO feed_catalog VALUES(?,0,'',0,?)",(feed,_default_offset(feed)))
        offset = db.execute("SELECT offset FROM feed_catalog WHERE feed=?",(feed,)).fetchone()["offset"]
        maximum = db.execute("SELECT coalesce(max(ordinal),0) FROM episode_catalog WHERE feed=?",(feed,)).fetchone()[0]
        pending = {}
        matched = []
        for episode in result["episodes"]:
            row = _find(db,feed,episode)
            aliases = list(_aliases(episode))
            identity = row["identity"] if row else digest(aliases[0]) if aliases else None
            matched.append((episode,identity))
            if identity is not None:
                pending.setdefault(identity,{"episode":episode,"ordinal":row["ordinal"] if row else None})
        fresh = sorted(((identity,item) for identity,item in pending.items() if item["ordinal"] is None),
                       key=lambda pair:(publication(pair[1]["episode"].get("date",""))[1]
                                        if publication(pair[1]["episode"].get("date",""))[1] is not None else float("inf"),
                                        pair[0]))
        for identity,item in fresh:
            maximum += 1
            item["ordinal"] = maximum
        for identity,item in pending.items():
            episode = item["episode"]
            db.execute("INSERT INTO episode_catalog VALUES(?,?,?,?) ON CONFLICT(feed,identity) "
                       "DO UPDATE SET data=excluded.data",
                       (feed,identity,item["ordinal"],json.dumps(episode)))
            for kind,value in _aliases(episode):
                db.execute("INSERT OR IGNORE INTO episode_aliases VALUES(?,?,?,?)",(feed,kind,value,identity))
        db.execute("UPDATE feed_catalog SET updated=?,error='' WHERE feed=?",(time.time(),feed))
        episodes = [_numbered(episode,pending[identity]["ordinal"] if identity else None,offset)
                    for episode,identity in matched]
    return {**result,"episodes":episodes,"numbering":settings(store,url)}


def resolve(db,episode):
    feed = show_key(episode["feed"])
    row = _find(db,feed,episode)
    state = db.execute("SELECT * FROM feed_catalog WHERE feed=?",(feed,)).fetchone()
    if row:
        cached = json.loads(row["data"])
        metadata = {key:cached[key] for key in (
            "date","published_at","episode_number","description","show_description","show_notes") if key in cached}
        metadata["publisher_episode_number"] = cached.get("episode_number")
        value = _numbered({**episode,**metadata},row["ordinal"],state["offset"])
    else:
        value = _numbered(episode,None,state["offset"] if state else _default_offset(feed))
        if state and not state["error"]:
            value["metadata_notice"] = "No unique GUID/enclosure match in the available RSS catalog. The episode number may be unavailable."
    if state and state["error"]:
        value["metadata_notice"] = "RSS metadata refresh failed: "+state["error"]+" Saved publication details remain available."
    return value


def settings(store,url):
    feed = show_key(url)
    with store.connection() as db:
        row = db.execute("SELECT * FROM feed_catalog WHERE feed=?",(feed,)).fetchone()
        count = db.execute("SELECT coalesce(max(ordinal),0) FROM episode_catalog WHERE feed=?",(feed,)).fetchone()[0]
    return {"revision":row["revision"] if row else 0,"offset":row["offset"] if row else _default_offset(feed),
            "example_base":count or 1}


def set_offset(store,url,revision,offset):
    feed = show_key(url)
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO feed_catalog VALUES(?,0,'',0,?)",(feed,_default_offset(feed)))
        state = db.execute("SELECT * FROM feed_catalog WHERE feed=?",(feed,)).fetchone()
        if state["revision"] != revision:
            raise Conflict("Episode numbering changed. Reload before saving the show offset.")
        values = [row["ordinal"] for row in db.execute("SELECT ordinal,data FROM episode_catalog WHERE feed=?",(feed,))
                  if not podcast_episode_number(json.loads(row["data"]).get("episode_number"))]
        if any(not 1 <= ordinal+offset <= 999999999 for ordinal in values or [1]):
            raise ValueError("The offset must keep every local episode number between 1 and 999999999.")
        if state["offset"] != offset:
            db.execute("UPDATE feed_catalog SET offset=?,revision=revision+1 WHERE feed=?",(offset,feed))
    return settings(store,url)


def refresh_missing(store,job_id):
    job = store.get(job_id)
    if job["episode"].get("local_episode_number") is not None:
        return
    feed = show_key(job["episode"]["feed"])
    with store.connection() as db:
        state = db.execute("SELECT updated FROM feed_catalog WHERE feed=?",(feed,)).fetchone()
    if state and state["updated"] > time.time()-600:
        return
    from .intake import load_feed
    try:
        load_feed(job["episode"]["feed"],store.root)
    except ValueError as error:
        with store.connection() as db:
            db.execute("INSERT INTO feed_catalog VALUES(?,?,?,0,?) ON CONFLICT(feed) "
                       "DO UPDATE SET updated=excluded.updated,error=excluded.error",
                       (feed,time.time(),str(error),_default_offset(feed)))
