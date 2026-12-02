import copy
import json
import sqlite3

from rss2vid_local.store import Store
from rss2vid_local.models import digest


def legacy_database(tmp_path):
    seed = Store(tmp_path / "seed")
    job = seed.create({"feed":"https://example.org/feed","url":"https://example.org/a.mp3","title":"History fixture"})
    cues = [{"id":f"{n:032x}","start_us":n*1_000_000,"end_us":(n+1)*1_000_000,
             "text":"Original caption with enough context to preserve."} for n in range(500)]
    first = {"speaker_revision":0,"cues":cues,"speakers":[{"id":"a"*32,"person_id":"person-a"}]}
    second = copy.deepcopy(first)
    second["speaker_revision"] = 1
    second["cues"][12]["text"] = "One deliberate human correction."
    third = copy.deepcopy(second)
    third["speaker_revision"] = 2
    third["speakers"][0]["person_id"] = "person-b"
    third["speakers"][0]["crop"] = {"x":.2,"y":.3,"zoom":1.4}
    job.update(source_hash="original-source",history=[first,copy.deepcopy(first),second,third])
    folder = tmp_path / "legacy"
    folder.mkdir()
    archived = {"fields":{"history":[second,third],"cues":cues},"featured":[],"camera":None}
    with sqlite3.connect(folder / "review.sqlite3") as db:
        db.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY,identity TEXT UNIQUE,data TEXT NOT NULL)")
        db.execute("INSERT INTO jobs VALUES(?,?,?)",(job["id"],"legacy",json.dumps(job)))
        db.execute("CREATE TABLE episode_audio_timelines(job_id TEXT,source_hash TEXT,data TEXT,"
                   "PRIMARY KEY(job_id,source_hash))")
        db.execute("INSERT INTO episode_audio_timelines VALUES(?,?,?)",
                   (job["id"],"alternate-source",json.dumps(archived)))
    return folder,job,archived


def test_migration_preserves_exact_history_and_backup_without_hot_snapshots(tmp_path):
    folder, original, archived = legacy_database(tmp_path)
    store = Store(folder)
    assert store.get(original["id"])["history"] == original["history"]
    with store.connection() as db:
        raw = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (original["id"],)).fetchone()[0])
        assert raw["history"] == [], "Old full snapshots must leave the frequently parsed job document"
        timeline = json.loads(db.execute("SELECT data FROM episode_audio_timelines").fetchone()[0])
        assert timeline["fields"]["history"] == []
        size = db.execute("SELECT sum(length(patch)) FROM job_history").fetchone()[0]
        assert size < len(json.dumps(original["history"])) // 4
    backups = list((folder / "backups").glob("before-history-*.sqlite3"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as db:
        assert json.loads(db.execute("SELECT data FROM jobs").fetchone()[0]) == original
        assert json.loads(db.execute("SELECT data FROM episode_audio_timelines").fetchone()[0]) == archived
    assert Store(folder).get(original["id"])["history"] == original["history"]
    assert list((folder / "backups").glob("before-history-*.sqlite3")) == backups


def test_history_is_source_bound_and_light_reads_keep_undo_metadata(tmp_path):
    folder, original, archived = legacy_database(tmp_path)
    store = Store(folder)
    light = store.get(original["id"], history=False)
    assert not light["history"]
    assert all("cues" not in entry for entry in light["_assignment_history"])
    assert light["_assignment_history"][-1]["speakers"] == original["history"][-1]["speakers"]
    light["source_hash"] = "alternate-source"
    store.save_pipeline(light)
    assert store.get(original["id"])["history"] == archived["fields"]["history"]
    current = store.get(original["id"])
    current["history"].append({"speaker_revision":3,"cues":[],"speakers":[]})
    store.save_pipeline(current)
    store.save_pipeline(current)
    assert store.get(original["id"])["history"] == [*archived["fields"]["history"],current["history"][-1]]
    current["source_hash"] = "original-source"
    current["history"] = []
    store.save_pipeline(current)
    assert Store(folder).get(original["id"])["history"] == original["history"]


def test_appending_history_does_not_materialize_all_previous_snapshots(tmp_path, monkeypatch):
    folder, original, _ = legacy_database(tmp_path)
    store = Store(folder)
    job = store.get(original["id"], history=False)
    added = {"speaker_revision":4,"cues":[],"speakers":[]}
    job["history"] = [added]
    with monkeypatch.context() as checks:
        checks.setattr("rss2vid_local.job_history.read_history",
                       lambda *a: (_ for _ in ()).throw(AssertionError("Do not expand all old snapshots to append one edit")))
        store.save_pipeline(job)
    assert store.get(original["id"])["history"] == [*original["history"],added]


def test_history_preserves_nested_numeric_types_and_signed_zero(tmp_path):
    seed = Store(tmp_path / "studio")
    job = seed.create({"feed":"https://example.org/feed","url":"https://example.org/a.mp3","title":"Exact numbers"})
    job["history"] = [
        {"speakers":[{"crop":{"zoom":1,"x":0.0},"confirmed":True}]},
        {"speakers":[{"crop":{"zoom":1.0,"x":-0.0},"confirmed":1}]},
        {"speakers":[{"crop":{"zoom":1,"x":0},"confirmed":False}]},
    ]
    seed.save_pipeline(job)
    assert digest(seed.get(job["id"])["history"]) == digest(job["history"])
