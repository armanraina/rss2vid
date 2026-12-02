"""Indexed read models and inexpensive change tokens for library/editor polling."""
import json

from .audio import show_key
from .readiness import speaker_readiness


def project_document(raw):
    from .guest_review import project
    job = json.loads(raw)
    readiness = speaker_readiness(job)
    return json.dumps({
        "source":job.get("source", ""), "source_hash":job.get("source_hash", ""),
        "duration_us":job.get("duration_us", 0), "local_audio":job.get("local_audio"),
        "workflow_phase":job.get("workflow",{}).get("phase",""),"has_transcript":bool(job.get("cues")),
        "readiness":{key:readiness[key] for key in ("ready","unresolved","reasons")},
        "guest":project(job,readiness),
    }, separators=(",", ":"))


def register(db):
    db.create_function("rss_feed_key", 1, show_key, deterministic=True)
    db.create_function("rss_episode_status", 1, project_document, deterministic=True)


def track_tables(db):
    existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    tables = {"jobs":"id", "tasks":"job_id", "artifacts":"job_id",
              "camera_links":"job_id", "ad_edits":"job_id", "batch_items":"job_id",
              "show_profiles":None, "production_settings":None, "show_audio":None,
              "episode_catalog":None, "feed_catalog":None, "library_feeds":None,
              "show_destinations":None, "voice_references":None, "voice_queries":"job_id",
              "youtube_transfers":None,"camera_position_runs":"job_id",
              "camera_seating_templates":None,"camera_seating_confirmations":None}
    for table, job_key in tables.items():
        if table not in existing:
            continue
        for action in ("INSERT", "UPDATE", "DELETE"):
            record = "OLD" if action == "DELETE" else "NEW"
            columns = " OF status,progress,message,cancel" if table == "tasks" and action == "UPDATE" else ""
            condition = " WHEN NEW.data<>OLD.data" if table == "jobs" and action == "UPDATE" else ""
            job_change = (f"INSERT INTO job_versions SELECT {record}.{job_key},1 WHERE {record}.{job_key} IS NOT NULL "
                          "ON CONFLICT(job_id) DO UPDATE SET version=version+1;"
                          if job_key else
                          "UPDATE studio_versions SET config_version=config_version+1 WHERE id=1;")
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS poll_{table}_{action.lower()}
                AFTER {action}{columns} ON {table}{condition} BEGIN
                    UPDATE studio_versions SET version=version+1 WHERE id=1;
                    {job_change}
                END""")
    if "batch_items" in existing:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS batch_feed_index(item_id TEXT PRIMARY KEY,feed_key TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS batch_feed_lookup ON batch_feed_index(feed_key);
            CREATE TRIGGER IF NOT EXISTS batch_feed_insert AFTER INSERT ON batch_items BEGIN
                INSERT INTO batch_feed_index VALUES(NEW.id,rss_feed_key(NEW.feed));
            END;
            CREATE TRIGGER IF NOT EXISTS batch_feed_update AFTER UPDATE OF feed ON batch_items BEGIN
                UPDATE batch_feed_index SET feed_key=rss_feed_key(NEW.feed) WHERE item_id=NEW.id;
            END;
            CREATE TRIGGER IF NOT EXISTS batch_feed_delete AFTER DELETE ON batch_items BEGIN
                DELETE FROM batch_feed_index WHERE item_id=OLD.id;
            END;
        """)
        db.execute("INSERT OR IGNORE INTO batch_feed_index SELECT id,rss_feed_key(feed) FROM batch_items")


def install(store):
    with store.connection() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS episode_status(
                job_id TEXT PRIMARY KEY,feed_key TEXT NOT NULL,episode TEXT NOT NULL,
                title TEXT NOT NULL,stage TEXT,duration_us INTEGER NOT NULL,data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS episode_status_feed ON episode_status(feed_key);
            CREATE TABLE IF NOT EXISTS studio_versions(
                id INTEGER PRIMARY KEY CHECK(id=1),version INTEGER NOT NULL,config_version INTEGER NOT NULL);
            INSERT OR IGNORE INTO studio_versions VALUES(1,0,0);
            CREATE TABLE IF NOT EXISTS job_versions(job_id TEXT PRIMARY KEY,version INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS task_active_library ON tasks(status,created);
            CREATE INDEX IF NOT EXISTS task_job_library ON tasks(job_id,status,created);
            CREATE INDEX IF NOT EXISTS artifact_job_library ON artifacts(job_id);
            CREATE TABLE IF NOT EXISTS task_progress(
                task_id TEXT PRIMARY KEY,phase TEXT NOT NULL,started REAL NOT NULL,
                initial_progress REAL NOT NULL,last_progress REAL NOT NULL,updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS queue_version(id INTEGER PRIMARY KEY CHECK(id=1),version INTEGER NOT NULL);
            INSERT OR IGNORE INTO queue_version VALUES(1,0);
            CREATE TRIGGER IF NOT EXISTS queue_insert AFTER INSERT ON tasks BEGIN
                UPDATE queue_version SET version=version+1 WHERE id=1;
            END;
            CREATE TRIGGER IF NOT EXISTS queue_delete AFTER DELETE ON tasks BEGIN
                UPDATE queue_version SET version=version+1 WHERE id=1;
            END;
            CREATE TRIGGER IF NOT EXISTS queue_update AFTER UPDATE OF status ON tasks
                WHEN NEW.status<>OLD.status BEGIN
                UPDATE queue_version SET version=version+1 WHERE id=1;
            END;
        """)
        projection = """INSERT INTO episode_status VALUES(
            NEW.id,rss_feed_key(json_extract(NEW.data,'$.episode.feed')),
            json_extract(NEW.data,'$.episode'),json_extract(NEW.data,'$.title'),
            json_extract(NEW.data,'$.stage'),coalesce(json_extract(NEW.data,'$.duration_us'),0),
            rss_episode_status(json_remove(NEW.data,'$.history')))
            ON CONFLICT(job_id) DO UPDATE SET feed_key=excluded.feed_key,episode=excluded.episode,
                title=excluded.title,stage=excluded.stage,duration_us=excluded.duration_us,data=excluded.data;"""
        db.execute(f"CREATE TRIGGER IF NOT EXISTS episode_status_insert AFTER INSERT ON jobs BEGIN {projection} END")
        db.execute(f"CREATE TRIGGER IF NOT EXISTS episode_status_update AFTER UPDATE OF data ON jobs "
                   f"WHEN NEW.data<>OLD.data BEGIN {projection} END")
        db.execute("""CREATE TRIGGER IF NOT EXISTS episode_status_delete AFTER DELETE ON jobs BEGIN
            DELETE FROM episode_status WHERE job_id=OLD.id;
            END""")
        db.execute("""INSERT OR IGNORE INTO episode_status
            SELECT id,rss_feed_key(json_extract(data,'$.episode.feed')),json_extract(data,'$.episode'),
                json_extract(data,'$.title'),json_extract(data,'$.stage'),
                coalesce(json_extract(data,'$.duration_us'),0),rss_episode_status(json_remove(data,'$.history'))
            FROM jobs WHERE id NOT IN (SELECT job_id FROM episode_status)""")
        track_tables(db)
        if not db.execute("SELECT 1 FROM studio_migrations WHERE name='episode-presentation-v1'").fetchone():
            db.execute("UPDATE episode_status SET data=rss_episode_status((SELECT json_remove(data,'$.history') "
                       "FROM jobs WHERE id=episode_status.job_id)) WHERE "
                       "json_type(data,'$.workflow_phase') IS NULL OR json_type(data,'$.has_transcript') IS NULL")
            db.execute("UPDATE studio_versions SET version=version+1 WHERE id=1")
            db.execute("INSERT INTO studio_migrations VALUES('episode-presentation-v1')")
        if not db.execute("SELECT 1 FROM studio_migrations WHERE name='guest-review-v1'").fetchone():
            db.execute("UPDATE episode_status SET data=rss_episode_status((SELECT json_remove(data,'$.history') "
                       "FROM jobs WHERE id=episode_status.job_id)) WHERE json_type(data,'$.guest') IS NULL")
            db.execute("UPDATE studio_versions SET version=version+1 WHERE id=1")
            db.execute("INSERT INTO studio_migrations VALUES('guest-review-v1')")


def _source_issues(store, db, job_id):
    from .episode_audio import source_issue
    rows = db.execute("SELECT job_id,data FROM episode_status "
                      "WHERE json_extract(data,'$.local_audio') IS NOT NULL" +
                      (" AND job_id=?" if job_id is not None else "") + " ORDER BY job_id",
                      (job_id,) if job_id is not None else ())
    return ",".join(row["job_id"] for row in rows
                    if source_issue(json.loads(row["data"]), store.root / "jobs" / row["job_id"]))


def version(store, *, job_id=None):
    with store.connection() as db:
        issues = _source_issues(store, db, job_id)
        if job_id is None:
            return f"{db.execute('SELECT version FROM studio_versions WHERE id=1').fetchone()[0]}-{issues}"
        row = db.execute("SELECT coalesce((SELECT version FROM job_versions WHERE job_id=?),0),"
                         "config_version,(SELECT version FROM queue_version WHERE id=1) "
                         "FROM studio_versions WHERE id=1", (job_id,)).fetchone()
        return f"{row[0]}-{row[1]}-{row[2]}-{issues}"
