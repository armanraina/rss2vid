"""Compact persisted episode catalog. Reading the library never fetches a feed."""
import json
import time

from .audio import show_key
from .catalog import episode_identity, resolve
from .show_artwork import artwork_info


def remember_feed(store, url, result):
    feed = show_key(url)
    with store.connection() as db:
        db.execute("INSERT INTO library_feeds VALUES(?,?,?,?,?,?,?) ON CONFLICT(feed) DO UPDATE SET "
                   "url=excluded.url,title=excluded.title,artwork=excluded.artwork,"
                   "language=excluded.language,updated=excluded.updated,error=''",
                   (feed,url,result["show"],result.get("artwork",""),result.get("language","en"),
                    time.time(),""))


def catalog_episode(store, feed, identity):
    with store.connection() as db:
        row = db.execute("SELECT data FROM episode_catalog WHERE feed=? AND identity=?",
                         (show_key(feed),identity)).fetchone()
        if row:
            return resolve(db,json.loads(row["data"]))
        for row in db.execute("SELECT episode FROM episode_status WHERE feed_key=?", (show_key(feed),)):
            episode = json.loads(row["episode"])
            if show_key(episode["feed"])==show_key(feed) and episode_identity(db,episode)==identity:
                return resolve(db,episode)
    raise KeyError("Episode no longer exists in this saved podcast")


def library(store, feed=None, *, projection=None):
    requested = show_key(feed) if feed else None
    with store.connection() as db:
        feeds = {row["feed"]:dict(row) for row in db.execute("SELECT * FROM library_feeds")}
        catalog = db.execute("SELECT feed,identity,ordinal,data FROM episode_catalog" +
                             (" WHERE feed=?" if requested else ""), (requested,) if requested else ()).fetchall()
        jobs = db.execute("SELECT job_id AS id,episode,title,stage,duration_us FROM episode_status" +
                          (" WHERE feed_key=?" if requested else "") + " ORDER BY rowid",
                          (requested,) if requested else ()).fetchall()
        rows = {}
        for item in catalog:
            episode = resolve(db,json.loads(item["data"]))
            key = (item["feed"],item["identity"])
            rows[key] = {"identity":item["identity"],"feed":item["feed"],"episode":episode,"job_id":None,
                         "duration_us":0,"status":"new","message":"","artifact_id":None,"item_id":None}
            feeds.setdefault(item["feed"],{"feed":item["feed"],"title":episode.get("show","Podcast"),"error":""})
        for item in jobs:
            episode = resolve(db,json.loads(item["episode"]))
            key = (show_key(episode["feed"]),episode_identity(db,episode))
            feeds.setdefault(key[0],{"feed":key[0],"title":episode.get("show","Podcast"),"error":""})
            row = rows.setdefault(key,{"identity":key[1],"feed":key[0],"episode":episode,
                "job_id":None,"duration_us":0,"status":"new","message":"","artifact_id":None,"item_id":None})
            if row["job_id"] is None:
                row.update(job_id=item["id"],duration_us=item["duration_us"] or 0)
                row["episode"] = {**row["episode"],"title":item["title"]}
        active = {row["job_id"]:dict(row) for row in db.execute(
            "SELECT job_id,status,kind,progress,message FROM tasks WHERE status IN ('queued','running')")}
        latest = {}
        for item in db.execute("SELECT job_id,id,json_extract(data,'$.snapshot.output_id') AS output "
                               "FROM artifacts ORDER BY rowid"):
            if item["output"]=="episode":
                latest[item["job_id"]] = item["id"]
        for row in rows.values():
            if row["job_id"] in latest:
                row.update(status="review",artifact_id=latest[row["job_id"]])
            if row["job_id"] in active:
                task = active[row["job_id"]]
                row.update(status="uploading" if task["kind"]=="youtube-upload" else "preparing",
                           message=task["message"],progress=task["progress"])
        if projection is None and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='batch_items'").fetchone():
            from .batch_library import project
            projection = {"items":[item for key in feeds if not requested or key==requested
                                   for item in project(store,db,key,summary=True).values()]}
        if projection:
            for item in projection.get("items",[]):
                key = (show_key(item["feed"]),item["identity"])
                if key in rows:
                    rows[key].update({name:item[name] for name in
                        ("job_id","status","message","artifact_id","item_id","transfer_id",
                         "retryable","releasable","version_check_required","failure_kind",
                         "continue_preparation") if name in item})
        for row in rows.values():
            episode = row.pop("episode")
            if not row["duration_us"]:
                row["duration_us"] = episode.get("rss_duration_us") or 0
            row.update(title=episode["title"],date=episode.get("publication_date"),
                episode_number=episode.get("episode_number"),episode_header=episode.get("episode_header",""),
                number_source=episode.get("episode_number_source"),enclosures=episode.get("enclosures",[]))
        from .episode_progress import apply
        apply(rows.values(), db)
        shows = [{"feed":key,"title":value["title"],"error":value.get("error",""),
                  **artwork_info(store,db,key)}
                 for key,value in feeds.items()]
    episodes = [row for row in rows.values() if not requested or row["feed"]==requested]
    episodes.sort(key=lambda row:(row["date"] or "",row["episode_number"] or 0,row["identity"]),reverse=True)
    counts = {}
    for row in episodes:
        counts[row["status"]] = counts.get(row["status"],0)+1
    return {"shows":sorted(shows,key=lambda show:(show["title"],show["feed"])),"episodes":episodes,"counts":counts}


def episode_state(store, job):
    with store.connection() as db:
        identity = episode_identity(db,job["episode"])
    return next(row["state"] for row in library(store,job["episode"]["feed"])["episodes"]
                if row["identity"] == identity)
