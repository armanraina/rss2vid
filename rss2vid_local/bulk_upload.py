"""Confirm exactly the reviewed full-episode versions shown in the backlog selection."""
import json

from . import youtube
from .audio import show_key
from .batch_library import project
from .catalog import episode_identity
from .models import digest
from .store import Conflict


def _plan(accounts, db, job_ids, channel_id, made_for_kids, *, sizes=None):
    store = accounts.store
    grant = accounts.grant()
    if grant["channel"]["id"] != channel_id:
        raise Conflict("The connected YouTube channel changed. Review the destination again.")
    if type(made_for_kids) is not bool or not 1 <= len(job_ids) <= 100:
        raise ValueError("Choose 1-100 episodes and confirm the audience")
    jobs = {}
    by_feed = {}
    for job_id in dict.fromkeys(job_ids):
        row = db.execute("SELECT json_extract(data,'$.episode') FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row:
            ep = json.loads(row[0])
            feed, identity = show_key(ep["feed"]), episode_identity(db, ep)
            by_feed.setdefault(feed, set()).add(identity)
            jobs[job_id] = (feed, identity)
    projected = {feed: project(store, db, feed, identities=keys) for feed, keys in by_feed.items()}
    eligible, excluded, records, seen, sums = [], [], [], set(), set()
    for job_id in dict.fromkeys(job_ids):
        pair = jobs.get(job_id)
        item = projected[pair[0]][pair[1]] if pair else None
        if not item or item["job_id"] != job_id or pair in seen:
            reason = "Not a distinct prepared episode"
        elif item["status"] != "ready":
            reason = item["message"] or "Only reviewed, ready full episodes are eligible"
        else:
            try:
                youtube.check_show_destination(store, pair[0], channel_id)
                a = youtube._approved(store, item["artifact_id"], False)
                checksum = a["hashes"]["video.mp4"]
                prior = db.execute("SELECT 1 FROM youtube_transfers WHERE dedup=? AND status<>'manual_only'",
                                   (digest([channel_id, checksum]),)).fetchone()
                if prior or checksum in sums:
                    raise ValueError("These bytes already have a transfer or appear earlier in this selection")
                if sizes is not None and a["id"] not in sizes:
                    raise ValueError("Not a verified member of this confirmation")
                title = a["snapshot"]["title"].replace("<", "").replace(">", "").strip()[:100]
                from .photo_credits import credit_text
                meta = youtube.UploadDetails(channel_id=channel_id, title=title, visibility="private",
                                            made_for_kids=made_for_kids,description=credit_text(a["snapshot"]))
                size = youtube.verified_size(store, a) if sizes is None else sizes[a["id"]]
            except (ValueError, OSError) as exc:
                reason = str(exc)
            else:
                eligible.append({"job_id": job_id, "artifact_id": a["id"], "version": a["key"], "title": title,
                                 **({"photo_credits":meta.description} if meta.description else {})})
                records.append((a, meta, size))
                sums.add(checksum)
                seen.add(pair)
                continue
        excluded.append({"job_id": job_id, "reason": reason})
    key = digest([grant["generation"], channel_id, made_for_kids, list(dict.fromkeys(job_ids)), eligible,
                  [(a["hashes"]["video.mp4"], digest(a["history"]),size) for a, _, size in records]])
    return ({"channel": grant["channel"], "count": len(eligible), "eligible": eligible,
             "excluded": excluded, "selection_key": key}, records, grant)


def preview(accounts, job_ids, channel_id, made_for_kids):
    with accounts.store.connection() as db:
        db.execute("BEGIN")
        plan, _, _ = _plan(accounts, db, job_ids, channel_id, made_for_kids)
    return plan


def confirm(accounts, job_ids, channel_id, made_for_kids, selection_key):
    store = accounts.store
    with store.connection() as db:
        db.execute("BEGIN")
        plan, records, _ = _plan(accounts, db, job_ids, channel_id, made_for_kids)
    if not records or plan["selection_key"] != selection_key:
        raise Conflict("The eligible selection changed. Review the exact count and versions again.")
    sizes = {a["id"]: size for a, _, size in records}
    channel = plan["channel"]
    credits = "\n\n".join(f"{meta.title}:\n{meta.description}" for _,meta,_ in records if meta.description)
    accounts.confirm(f"Upload exactly {len(records)} reviewed full episodes to YouTube as PRIVATE?\n\n"
                     f"Destination: {channel['title']} ({channel['id']})\n"
                     f"Made for kids: {'Yes' if made_for_kids else 'No'}\nUse the shown titles and photo credits, if any.\n"
                     f"Selection: {selection_key[:16]}\n\nYou confirm rights to these exact versions; "
                     "no other episodes or later versions are authorized. Review in YouTube Studio."
                     + (f"\n\n{credits}" if credits else ""))
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current, records, grant = _plan(accounts, db, job_ids, channel_id, made_for_kids, sizes=sizes)
        if current["selection_key"] != selection_key:
            raise Conflict("Selection changed during Windows confirmation. Nothing was queued; review again.")
        tasks = []
        for a, meta, size in records:
            intent = youtube._record(accounts, a, meta, grant, "reviewed_batch", selection_key,
                                     transaction=db, size=size)
            tasks.append(store.enqueue_in(db, a["job_id"], "youtube-upload",
                                          {"transfer_id": intent["id"], "reviewed_batch": True}))
    return {"count": len(tasks), "task_ids": tasks}
