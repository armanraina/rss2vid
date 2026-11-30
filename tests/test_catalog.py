import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import pytest
from fastapi.testclient import TestClient

from rss2vid_local import intake
from rss2vid_local.api import create_app
from rss2vid_local.audio import SHOW_FEED
from rss2vid_local.models import Cue, Visual, digest
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store


def rss(items):
    return ('<rss xmlns:p="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel><title>Show</title>' +
            "".join(f'<item><guid>{identity}</guid><title>{identity}</title><pubDate>{date}</pubDate>'
                    f'<p:episode>{number}</p:episode>'
                    f'<enclosure url="https://example.org/{identity}.mp3" type="audio/mpeg"/></item>'
                    for identity,date,number in items) + '</channel></rss>').encode()


def fake_network(monkeypatch, items):
    calls = []
    def download(url, destination, *args):
        calls.append(url)
        destination.write_bytes(rss(items))
    monkeypatch.setattr(intake,"stream_download",download)
    return calls


def by_id(feed):
    return {episode["guid"]:episode for episode in feed["episodes"]}


def test_full_catalog_chronology_is_stable_across_order_rolling_and_older_discovery(tmp_path,monkeypatch):
    items = [("c","Tue, 03 Nov 2026 10:00:00 +0000",""),
             ("a","Sun, 01 Nov 2026 10:00:00 +0000",""),
             ("b","Mon, 02 Nov 2026 10:00:00 +0000","")]
    fake_network(monkeypatch,items)
    first = by_id(intake.load_feed("https://example.org/feed",tmp_path))
    assert {key:item.get("episode_number") for key,item in first.items()} == {"a":1,"b":2,"c":3}
    store = Store(tmp_path)
    job = store.create(first["b"])
    items.reverse()
    assert by_id(intake.load_feed("https://example.org/feed",tmp_path))["b"]["episode_number"] == 2
    items[:] = [("d","Wed, 04 Nov 2026 10:00:00 +0000",""),items[-1]]
    rolled = by_id(intake.load_feed("https://example.org/feed",tmp_path))
    assert rolled["d"]["episode_number"] == 4
    items[:] = [("older","Thu, 01 Oct 2026 10:00:00 +0000","")]
    assert intake.load_feed("https://example.org/feed",tmp_path)["episodes"][0]["episode_number"] == 5
    assert Store(tmp_path).get(job["id"])["episode"]["episode_number"] == 2


def test_equal_dates_and_undated_items_have_deterministic_order_and_explicit_missing_date(tmp_path,monkeypatch):
    items = [("z","bad",""),("b","Tue, 03 Nov 2026 10:00:00 +0000",""),
             ("a","Tue, 03 Nov 2026 10:00:00 +0000",""),("y","","")]
    fake_network(monkeypatch,items)
    first = by_id(intake.load_feed("https://example.org/feed",tmp_path))
    items.reverse()
    other = tmp_path/"other"; other.mkdir()
    second = by_id(intake.load_feed("https://example.org/feed",other))
    assert {key:item.get("local_episode_number") for key,item in first.items()} == {
        key:item.get("local_episode_number") for key,item in second.items()}
    assert {first["a"].get("local_episode_number"),first["b"].get("local_episode_number")} == {1,2}
    assert first["z"].get("publication_date") is None
    assert "Date unavailable" in first["z"].get("episode_header","")


@pytest.mark.parametrize("date,expected",[
    ("Sat, 28 Nov 2026 23:30:00 -0800","2026-11-28"),
    ("Sun, 29 Nov 2026 00:30:00 +1400","2026-11-29"),
    ("2026-11-28T23:30:00-08:00","2026-11-28"),("not a date",None),("",None)])
def test_rss_publication_calendar_date_does_not_shift_with_machine_timezone(date,expected):
    item = intake.parse_feed(rss([("a",date,"")]),"https://example.org/feed")["episodes"][0]
    assert item.get("publication_date") == expected


def test_anchor_offset_publisher_priority_reset_reload_and_next_release(tmp_path,monkeypatch):
    items = [(f"id{i}",format_datetime(datetime(2026,10,15,tzinfo=timezone.utc)+timedelta(days=i)),"")
             for i in reversed(range(45))]
    fake_network(monkeypatch,items)
    app = create_app(tmp_path,start_worker=False)
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        feed = client.post("/api/feed",json={"url":SHOW_FEED}).json()
        anchor = by_id(feed)["id44"]
        assert anchor.get("episode_number") == 47
        assert anchor.get("local_episode_number") == 45
        assert anchor.get("episode_header") == "Episode 47 · Nov 28, 2026"
        assert anchor.get("episode_number_source") == "local"
        job = app.state.store.create(anchor)
        revision = feed["numbering"]["revision"]
        changed = client.post("/api/show-numbering",json={"feed":SHOW_FEED,"revision":revision,"offset":0})
        assert changed.status_code == 200,changed.text
        assert Store(tmp_path).get(job["id"])["episode"]["episode_number"] == 45
        assert by_id(intake.load_feed(SHOW_FEED,tmp_path))["id44"]["episode_number"] == 45
        assert client.post("/api/show-numbering",json={"feed":SHOW_FEED,"revision":revision,"offset":3}).status_code == 409
        updated = client.post("/api/show-numbering",json={"feed":SHOW_FEED,
            "revision":changed.json()["revision"],"offset":2}).json()
        assert Store(tmp_path).get(job["id"])["episode"]["episode_number"] == 47
        assert client.post("/api/show-numbering",json={"feed":SHOW_FEED,
            "revision":updated["revision"],"offset":-50}).status_code == 400
    items.insert(0,("next","Sun, 29 Nov 2026 10:00:00 +0000",""))
    items.insert(0,("official","Mon, 30 Nov 2026 10:00:00 +0000","104"))
    latest = by_id(intake.load_feed(SHOW_FEED,tmp_path))
    assert latest["next"]["local_episode_number"] == 46 and latest["next"]["episode_number"] == 48
    assert latest["official"]["episode_number"] == 104
    assert latest["official"]["episode_number_source"] == "publisher"
    other = by_id(intake.load_feed("https://example.org/other",tmp_path))
    assert other["id44"]["episode_number"] == 45


def test_existing_job_resolves_by_enclosure_without_mutating_edits_or_old_approval(tmp_path,monkeypatch):
    calls = fake_network(monkeypatch,[("a","Fri, 27 Nov 2026 12:00:00 +0000",""),
                                     ("b","Sat, 28 Nov 2026 12:00:00 +0000","")])
    app = create_app(tmp_path,start_worker=False)
    store = app.state.store
    job = store.create({"feed":"https://example.org/feed","guid":"","url":"https://example.org/b.mp3",
                        "title":"Saved title","show":"Show"})
    job.update(source_hash="a"*64,duration_us=20_000_000,source="original.audio",
               visual=Visual(preset="studio_ring").model_dump(),
               cues=[Cue(start_us=0,end_us=20_000_000,text="Original words.").model_dump()],
               workflow={"phase":"ready","auto_preview":True})
    store.save_pipeline(job)
    old = snapshot(job,"episode",False)
    directory = store.job_dir(job["id"])/"old-final"; directory.mkdir()
    artifact = store.add_artifact(job["id"],old,directory,{})
    artifact.update(decision="approved",history=[{"decision":"approved"}])
    with store.connection() as db:
        db.execute("UPDATE artifacts SET data=? WHERE id=?",(json.dumps(artifact),artifact["id"]))
        original_job = db.execute("SELECT data FROM jobs").fetchone()[0]
        original_artifact = db.execute("SELECT data FROM artifacts").fetchone()[0]
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        url = f"/api/jobs/{job['id']}"
        response = client.post(url+"/preview",json={"revision":job["revision"]})
        assert response.status_code == 200,response.text
        current = response.json()
        assert current["episode"].get("episode_header") == "Episode 2 · Nov 28, 2026"
        assert current["episode"].get("episode_number_source") == "local"
        assert current["artifacts"][0]["decision"] == "approved" and current["artifacts"][0]["stale"]
        assert current["preview_key"] == digest(snapshot(store.get(job["id"]),"episode",True))
        assert client.post(url+"/preview",json={"revision":job["revision"]}).status_code == 200
    assert calls == ["https://example.org/feed"]
    with store.connection() as db:
        after = json.loads(db.execute("SELECT data FROM jobs").fetchone()[0])
        before = json.loads(original_job)
        assert {k:v for k,v in after.items() if k!="workflow"} == {k:v for k,v in before.items() if k!="workflow"}
        assert db.execute("SELECT data FROM artifacts").fetchone()[0] == original_artifact
        assert db.execute("SELECT count(*) FROM preview_requests").fetchone()[0] == 1


def test_metadata_failure_is_visible_nonblocking_and_does_not_repeat_on_each_preview(tmp_path,monkeypatch):
    calls = []
    def unavailable(*args):
        calls.append(1)
        raise ValueError("Feed unavailable")
    monkeypatch.setattr(intake,"stream_download",unavailable)
    app = create_app(tmp_path,start_worker=False)
    job = app.state.store.create({"feed":"https://example.org/feed","guid":"a",
        "url":"https://example.org/a.mp3","title":"Saved","show":"Show",
        "date":"Sat, 28 Nov 2026 23:30:00 -0800"})
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        for _ in range(2):
            response = client.post(f"/api/jobs/{job['id']}/preview",json={"revision":job["revision"]})
            assert response.status_code == 200,response.text
            assert "Feed unavailable" in response.json()["episode"].get("metadata_notice","")
            assert response.json()["episode"].get("publication_date") == "2026-11-28"
            assert response.json()["episode"].get("episode_number") is None
    assert len(calls) == 1


def test_metadata_refresh_rechecks_the_revision_after_its_network_wait(tmp_path,monkeypatch):
    app = create_app(tmp_path,start_worker=False)
    store = app.state.store
    job = store.create({"feed":"https://example.org/feed","guid":"a",
                        "url":"https://example.org/a.mp3","title":"Saved"})
    def download(url,destination,*args):
        store.edit(job["id"],job["revision"],{"title":"Another saved edit"})
        destination.write_bytes(rss([("a","Sat, 28 Nov 2026 10:00:00 +0000","")]))
    monkeypatch.setattr(intake,"stream_download",download)
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        response = client.post(f"/api/jobs/{job['id']}/preview",json={"revision":job["revision"]})
        assert response.status_code == 409,response.text


def test_reused_enclosure_does_not_merge_distinct_guids_or_guess_anonymous_jobs(tmp_path,monkeypatch):
    items = [("a","Fri, 27 Nov 2026 10:00:00 +0000","")]
    fake_network(monkeypatch,items)
    intake.load_feed("https://example.org/feed",tmp_path)
    items[:] = [("b","Sat, 28 Nov 2026 10:00:00 +0000","")]
    monkeypatch.setattr(intake,"stream_download",lambda url,destination,*args:
        destination.write_bytes(rss(items).replace(b"/b.mp3",b"/a.mp3")))
    second = intake.load_feed("https://example.org/feed",tmp_path)["episodes"][0]
    assert second["episode_number"] == 2
    job = Store(tmp_path).create({"feed":"https://example.org/feed","guid":"",
                                 "url":"https://example.org/a.mp3","title":"Ambiguous"})
    assert job["episode"]["episode_number"] is None
    assert "unique" in job["episode"]["metadata_notice"]


@pytest.mark.parametrize("preset",["studio_ring","margin_notes","classic"])
def test_number_and_date_share_sample_final_keys_and_do_not_change_clips(preset):
    from rss2vid_local.models import Clip
    job = {"id":"a"*32,"source_hash":"b"*64,"duration_us":20_000_000,"title":"Title",
           "brand":{"show":"Podcast","logo":"","accent":"#83e6c2"},
           "visual":Visual(preset=preset).model_dump(),"cues":[],
           "speakers":[],"speaker_turns":[],
           "clips":[Clip(start_us=0,end_us=15_000_000,title="Clip").model_dump()],
           "episode":{"episode_number":47,"episode_number_source":"local","publication_date":"2026-11-28"}}
    sample = snapshot(job,"episode",True,0)
    final = snapshot(job,"episode",False)
    assert sample.get("episode_header") == final.get("episode_header") == "Episode 47 · Nov 28, 2026"
    clip = snapshot(job,job["clips"][0]["id"],False)
    job["episode"]["publication_date"] = "2026-11-29"
    assert snapshot(job,"episode",False) != final
    assert snapshot(job,job["clips"][0]["id"],False) == clip
