import json

import pytest
from fastapi.testclient import TestClient

from rss2vid_local.api import create_app
from rss2vid_local.catalog import remember
from rss2vid_local.store import Store


FEED = "https://example.org/library.xml"


def episode(number):
    return {"feed":FEED,"guid":f"episode-{number}","title":f"Episode {number}","show":"Fixture podcast",
            "date":f"Mon, {number:02d} Nov 2026 10:00:00 GMT","description":"x"*5000,
            "url":f"https://example.org/{number}.mp3",
            "enclosures":[{"url":f"https://example.org/{number}.mp3","type":"audio/mpeg","length":"100"}]}


def test_saved_catalog_and_old_jobs_share_one_compact_library(tmp_path):
    from rss2vid_local.library import library
    store = Store(tmp_path)
    feed = {"show":"Fixture podcast","language":"en","artwork":"","episodes":[episode(2),episode(1)]}
    remember(store,FEED,feed)
    job = store.create(episode(1))
    job["history"] = [{"text":"x"*1_000_000}]
    store.save_pipeline(job)
    before = json.dumps(store.get(job["id"]),sort_keys=True)
    first = library(store,FEED)
    assert len(first["episodes"]) == 2
    assert sum(row["job_id"] == job["id"] for row in first["episodes"]) == 1
    assert len(json.dumps(first)) < 10000
    assert first["shows"][0]["title"] == "Fixture podcast"
    remember(store,FEED,{**feed,"episodes":list(reversed(feed["episodes"]))})
    again = library(Store(tmp_path),FEED)
    assert {row["identity"] for row in first["episodes"]} == {row["identity"] for row in again["episodes"]}
    assert json.dumps(store.get(job["id"]),sort_keys=True) == before


def test_unloaded_legacy_show_is_visible_without_network(tmp_path, monkeypatch):
    from rss2vid_local.library import library
    store = Store(tmp_path)
    job = store.create(episode(1))
    monkeypatch.setattr("rss2vid_local.intake.load_feed",lambda *a: pytest.fail("No network on library GET"))
    value = library(store)
    assert value["episodes"][0]["job_id"] == job["id"]
    assert value["shows"][0]["feed"] == FEED


def test_hierarchical_settings_preserve_old_choices_and_reset_one_field(tmp_path):
    from rss2vid_local.production import read_settings, save_settings
    store = Store(tmp_path)
    job = store.create(episode(1))
    job.pop("settings_version",None)
    job.pop("settings_overrides",None)
    job["visual"] = {"preset":"margin_notes","background":"#101d27","accent":"#83e6c2",
                     "caption_size":"large","effect":"soft_rim","waveform":False,"featured":[]}
    store.save_pipeline(job)
    save_settings(store,"app","",0,{"preset":"studio_ring","caption_size":"standard"})
    assert store.get(job["id"])["visual"]["preset"] == "margin_notes"
    settings = read_settings(store,"episode",FEED,job["id"])
    assert settings["sources"]["preset"] == "saved_episode"
    save_settings(store,"episode",FEED,job["revision"],{"preset":None},job["id"])
    current = store.get(job["id"])
    assert current["visual"]["preset"] == "studio_ring"
    assert current["visual"]["caption_size"] == "large"
    assert current["visual"]["waveform"] is False
    assert read_settings(store,"episode",FEED,job["id"])["sources"]["preset"] == "app"


def test_new_episode_inherits_show_then_app_and_explicit_zero_offset_is_unchanged(tmp_path):
    from rss2vid_local.production import save_settings
    from rss2vid_local.catalog import set_offset,settings
    store = Store(tmp_path)
    save_settings(store,"app","",0,{"preset":"margin_notes"})
    save_settings(store,"show",FEED,0,{"caption_size":"large"})
    job = store.create(episode(1))
    assert job["visual"]["preset"] == "margin_notes"
    assert job["visual"]["caption_size"] == "large"
    save_settings(store,"show",FEED,1,{"caption_size":None})
    assert store.get(job["id"])["visual"]["caption_size"] == "standard"
    set_offset(store,FEED,0,0)
    assert settings(Store(tmp_path),FEED)["offset"] == 0


def test_library_routes_remain_local_and_handle_feed_error(tmp_path, monkeypatch):
    app = create_app(tmp_path,start_worker=False)
    with TestClient(app,base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/library").status_code == 200
        assert client.post("/api/library/feeds",json={"url":FEED}).status_code == 403
        client.headers.update({"Origin":"http://127.0.0.1:8765"})
        def offline(*args):
            raise ValueError("Offline fixture")
        monkeypatch.setattr("rss2vid_local.library_routes.load_feed",offline)
        assert client.post("/api/library/feeds",json={"url":FEED}).status_code == 400
        assert client.get("/api/library").status_code == 200


def test_show_destination_requires_matching_verified_channel_and_preserves_removal(tmp_path,monkeypatch):
    from contextlib import contextmanager
    from rss2vid_local.production import show_destination
    app = create_app(tmp_path,start_worker=False)
    class Account:
        def status(self):
            return {"channel":{"id":"verified-channel","title":"Fixture channel"}}
    @contextmanager
    def account(store):
        yield Account()
    monkeypatch.setattr("rss2vid_local.youtube.account_client",account)
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        value = {"feed":FEED,"revision":0,"channel_id":"wrong-channel"}
        assert client.post("/api/library/destination",json=value).status_code==400
        assert show_destination(app.state.store,FEED) is None
        value["channel_id"] = "verified-channel"
        saved = client.post("/api/library/destination",json=value)
        assert saved.status_code==200
        assert saved.json()["channel_title"]=="Fixture channel"
        assert client.post("/api/library/destination",json=value).status_code==409
        value.update(revision=1,channel_id="")
        assert client.post("/api/library/destination",json=value).status_code==200
        assert show_destination(Store(tmp_path),FEED)["channel_id"]==""


def test_full_export_does_not_export_or_approve_reels(tmp_path):
    from rss2vid_local.models import Clip,file_hash,identifier
    from rss2vid_local.pipeline import snapshot
    app = create_app(tmp_path,start_worker=False)
    store = app.state.store
    job = store.create(episode(1))
    clip = Clip(start_us=0,end_us=30_000_000,title="Independent reel",selected=True)
    job.update(source="fixture.wav",source_hash="fixture",duration_us=60_000_000,clips=[clip.model_dump()])
    store.save_pipeline(job)
    job = store.get(job["id"])
    artifacts = []
    for output in ("episode",clip.id):
        directory = store.job_dir(job["id"])/"outputs"/identifier()
        directory.mkdir(parents=True)
        (directory/"video.mp4").write_bytes(output.encode())
        artifact = store.add_artifact(job["id"],snapshot(job,output,False),directory,
                                      {"video.mp4":file_hash(directory/"video.mp4")})
        store.decide(artifact["id"],"approved","Fixture exact file")
        artifacts.append(artifact)
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        response = client.post(f"/api/library/jobs/{job['id']}/export",json={"artifact_id":artifacts[0]["id"]})
        assert response.status_code==200
        from pathlib import Path
        receipt = json.loads((Path(response.json()["directory"])/"review.json").read_text())
        assert [artifact["id"] for artifact in receipt["artifacts"]]==[artifacts[0]["id"]]
        assert client.post(f"/api/library/jobs/{job['id']}/export",
                           json={"artifact_id":artifacts[1]["id"]}).status_code==400
