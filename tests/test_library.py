import json

import pytest
from fastapi.testclient import TestClient

from rss2vid_local.api import create_app
from rss2vid_local.catalog import remember
from rss2vid_local.store import Store


FEED = "https://example.org/library.xml"


def test_settings_reject_stale_writes_and_non_boolean_waveforms(tmp_path):
    from rss2vid_local.production import read_settings, save_settings
    from rss2vid_local.store import Conflict
    store = Store(tmp_path)
    save_settings(store,"show",FEED,0,{"waveform":False})
    with pytest.raises(Conflict):
        save_settings(store,"show",FEED,0,{"accent":"#123456"})
    with pytest.raises(ValueError,match="waveform"):
        save_settings(store,"show",FEED,1,{"waveform":"false"})
    assert read_settings(store,"show",FEED)["values"]["waveform"] is False


def test_switch_to_automatic_icon_does_not_relabel_a_custom_logo(tmp_path):
    from rss2vid_local.production import resolve_job
    store = Store(tmp_path)
    job = store.create(episode(1),inherit_defaults=True)
    job["icon_mode"] = "custom"
    job["brand"]["logo"] = "old-custom.png"
    with store.connection() as db:
        resolved = resolve_job(db,job)
    assert resolved["icon_mode"] == "auto"
    assert resolved["brand"]["logo"] == ""


def test_episode_visual_edit_does_not_freeze_inherited_show_defaults(tmp_path):
    from rss2vid_local.production import save_settings
    store = Store(tmp_path)
    job = store.create(episode(1),inherit_defaults=True)
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as client:
        visual = {**job["visual"],"caption_size":"large"}
        response = client.patch(f"/api/jobs/{job['id']}",headers={"Origin":"http://127.0.0.1:8765"},
                                json={"revision":job["revision"],"visual":visual})
        assert response.status_code == 200,response.text
    save_settings(store,"app","",0,{"accent":"#ffcc55"})
    current = store.get(job["id"])
    assert current["visual"]["caption_size"] == "large"
    assert current["visual"]["accent"] == "#ffcc55"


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


def test_conditional_library_ignores_heartbeats_but_tracks_visible_changes(tmp_path):
    store = Store(tmp_path)
    job = store.create(episode(1))
    task = store.enqueue(job["id"], "transcript-refresh", {})
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as client:
        first = client.get("/api/library")
        etag = first.headers.get("etag")
        assert etag, "The compact catalog needs a cheap persisted change token"
        same = client.get("/api/library", headers={"If-None-Match":etag})
        assert same.status_code == 304 and not same.content
        with store.connection() as db:
            db.execute("UPDATE tasks SET heartbeat=123 WHERE id=?", (task,))
        assert client.get("/api/library", headers={"If-None-Match":etag}).status_code == 304
        store.progress(task,.45,"Transcribed 1516 s")
        changed = client.get("/api/library", headers={"If-None-Match":etag})
        assert changed.status_code == 200 and changed.headers["etag"] != etag
        filtered = client.get("/api/library",params={"feed":FEED},headers={"If-None-Match":changed.headers["etag"]})
        assert filtered.status_code == 200, "Tokens must not cross feed-filter boundaries"


def test_unchanged_editor_does_not_read_the_job_or_history(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.create(episode(1))
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as client:
        first = client.get(f"/api/jobs/{job['id']}?editor=true")
        etag = first.headers.get("etag")
        assert etag
        monkeypatch.setattr(client.app.state.store,"get",lambda *a,**k:pytest.fail("No document on unchanged poll"))
        same = client.get(f"/api/jobs/{job['id']}?editor=true",headers={"If-None-Match":etag})
        assert same.status_code == 304 and not same.content


def test_conditional_editor_notices_local_audio_damage_without_a_database_write(tmp_path):
    from rss2vid_local.episode_audio import _stamp
    store = Store(tmp_path)
    job = store.create(episode(1))
    audio = store.job_dir(job["id"]) / "local.wav"
    audio.write_bytes(b"fixture")
    job.update(source=audio.name,source_hash="fixture",local_audio={"stamp":_stamp(audio)})
    store.save_pipeline(job)
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as client:
        url = f"/api/jobs/{job['id']}?editor=true"
        first = client.get(url)
        assert first.status_code == 200 and not first.json().get("source_issue")
        catalog = client.get("/api/library")
        audio.write_bytes(b"fixture changed outside Studio")
        changed = client.get(url,headers={"If-None-Match":first.headers["etag"]})
        assert changed.status_code == 200 and changed.json()["source_issue"]
        assert changed.headers["etag"] != first.headers["etag"]
        catalog_changed = client.get("/api/library",headers={"If-None-Match":catalog.headers["etag"]})
        assert catalog_changed.status_code == 200
        assert catalog_changed.json()["episodes"][0]["failure_kind"] == "source"


def test_conditional_library_tracks_late_created_transfer_receipts(tmp_path):
    from rss2vid_local.youtube_account import Accounts
    app = create_app(tmp_path,start_worker=False)
    with TestClient(app,base_url="http://127.0.0.1:8765") as client:
        before = client.get("/api/library").headers["etag"]
        Accounts(app.state.store,None)
        with app.state.store.connection() as db:
            db.execute("INSERT INTO youtube_transfers(id,dedup,artifact_id,generation,status,total) "
                       "VALUES('receipt','dedup','artifact','generation','uploaded',10)")
        assert client.get("/api/library",headers={"If-None-Match":before}).status_code == 200


def test_catalog_saved_video_is_not_an_authoritative_approval_check(tmp_path, monkeypatch):
    from rss2vid_local.batch import Batch
    from rss2vid_local.batch_library import library_state
    from rss2vid_local.library import library
    from rss2vid_local.pipeline import snapshot
    store = Store(tmp_path)
    Batch(store)
    job = store.create(episode(1))
    job.update(source="fixture.wav", source_hash="fixture", duration_us=90_000_000)
    store.save_pipeline(job)
    directory = store.job_dir(job["id"]) / "output"
    directory.mkdir()
    artifact = store.add_artifact(job["id"], snapshot(store.get(job["id"]), "episode", False), directory, {})
    store.decide(artifact["id"], "approved", "Synthetic review")
    assert library_state(store, FEED)["counts"]["ready"] == 1
    with monkeypatch.context() as checks:
        checks.setattr("rss2vid_local.batch_library.snapshot", lambda *a: pytest.fail("No full render plan while polling"))
        row, = library(store, FEED)["episodes"]
        assert row["status"] == "review" and row["version_check_required"]
        assert row["artifact_id"] == artifact["id"]
    store.edit(job["id"], job["revision"], {"title":"Changed title"})
    assert library_state(store, FEED)["counts"]["ready"] == 0
    assert store.artifacts(job["id"])[0]["stale"]
    assert library(store, FEED)["episodes"][0]["status"] == "review"
    assert store.artifact(artifact["id"])["decision"] == "approved"


def test_summary_clears_only_the_displayed_resolved_voice_hold(tmp_path):
    from rss2vid_local.batch import Batch
    from rss2vid_local.library import library
    from rss2vid_local.models import Speaker
    store = Store(tmp_path)
    item, = Batch(store).queue_manual([episode(1)], True, "en")["items"]
    job = store.get(item["job_id"])
    voice = Speaker(id="a"*32, label="Speaker 1").model_dump()
    job.update(source="fixture.wav", duration_us=90_000_000, speakers=[voice],
               speaker_turns=[{"start_us":0,"end_us":80_000_000,"speaker_id":voice["id"]}])
    store.save_pipeline(job)
    with store.connection() as db:
        db.execute("UPDATE batch_items SET status='held',message='Review a voice' WHERE id=?", (item["id"],))
    assert library(store, FEED)["episodes"][0]["status"] == "held"
    job["speakers"][0]["not_main"] = True
    store.save_pipeline(job)
    assert library(store, FEED)["episodes"][0]["status"] == "review"
    with store.connection() as db:
        assert db.execute("SELECT status FROM batch_items WHERE id=?", (item["id"],)).fetchone()[0] == "held"
        assert db.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0


@pytest.mark.parametrize("source", ["", "fixture.wav"])
def test_interrupted_preparation_is_resumable_not_a_failure(tmp_path, source):
    from rss2vid_local.batch import Batch
    from rss2vid_local.library import library
    store = Store(tmp_path)
    item, = Batch(store).queue_manual([episode(1)], True, "en")["items"]
    job = store.get(item["job_id"])
    job["source"] = source
    store.save_pipeline(job)
    task = store.enqueue(job["id"], "batch_render", {})
    store.finish(task, "interrupted", "Worker stopped; retry stage")
    with store.connection() as db:
        db.execute("UPDATE batch_items SET status='failed',task_id=?,message='Worker stopped; retry stage' WHERE id=?",
                   (task, item["id"]))
    row, = library(store, FEED)["episodes"]
    assert row["status"] == ("review" if source else "new")
    assert row["continue_preparation"] and "failure_kind" not in row
    with store.connection() as db:
        assert db.execute("SELECT status FROM batch_items WHERE id=?", (item["id"],)).fetchone()[0] == "failed"


@pytest.mark.parametrize("old_status", ["interrupted", "failed"])
def test_new_success_supersedes_old_batch_failure_without_rewriting_history(tmp_path, old_status):
    from rss2vid_local.batch import Batch
    from rss2vid_local.library import library
    store = Store(tmp_path)
    item, = Batch(store).queue_manual([episode(1)], True, "en")["items"]
    job = store.get(item["job_id"])
    job["source"] = "fixture.wav"
    store.save_pipeline(job)
    old = store.enqueue(job["id"], "batch_render", {})
    store.finish(old, old_status, "Old preparation stopped")
    with store.connection() as db:
        db.execute("UPDATE batch_items SET status='failed',task_id=?,message='Old preparation stopped' WHERE id=?",
                   (old, item["id"]))
    newer = store.enqueue(job["id"], "workflow", {})
    store.finish(newer, "succeeded", "Ready for review")
    row, = library(store, FEED)["episodes"]
    assert row["status"] == "review"
    assert "failure_kind" not in row and not row.get("continue_preparation")
    with store.connection() as db:
        assert db.execute("SELECT status FROM batch_items WHERE id=?", (item["id"],)).fetchone()[0] == "failed"
        assert db.execute("SELECT status FROM tasks WHERE id=?", (old,)).fetchone()[0] == old_status


def test_real_preparation_failure_is_not_hidden_by_unrelated_reel_success(tmp_path):
    from rss2vid_local.batch import Batch
    from rss2vid_local.library import library
    store = Store(tmp_path)
    item, = Batch(store).queue_manual([episode(1)], True, "en")["items"]
    task = store.enqueue(item["job_id"], "batch_render", {})
    store.finish(task, "failed", "Local video encoder failed")
    with store.connection() as db:
        db.execute("UPDATE batch_items SET status='failed',task_id=?,message='Local video encoder failed' WHERE id=?",
                   (task, item["id"]))
    reel = store.enqueue(item["job_id"], "render", {"output_id": "clip-1"})
    store.finish(reel, "succeeded")
    row, = library(store, FEED)["episodes"]
    assert row["status"] == "failed" and row["failure_kind"] == "preparation"
    assert row["message"] == "Local video encoder failed"


def test_batch_scale_cold_summary_has_no_render_plans_or_full_edit_drafts(tmp_path, monkeypatch, record_property):
    import time
    from rss2vid_local.batch import Batch
    from rss2vid_local.library import library
    from rss2vid_local.models import Speaker
    store = Store(tmp_path)
    Batch(store)
    voices = [Speaker(id=f"{i+1:032x}", label=f"Speaker {i+1}", name=f"Host {i+1}", confirmed=True,
                      portrait=f"{i+1:064x}.png", portrait_confirmed=True).model_dump() for i in range(2)]
    turns = [{"start_us":i*1_000_000,"end_us":(i+1)*1_000_000,
              "speaker_id":voices[i%2]["id"]} for i in range(1800)]
    cues = [{**turn, "text":"Synthetic timing fixture."} for turn in turns]
    jobs = [store.create(episode(i+1)) for i in range(48)]
    with store.connection() as db:
        for i,job in enumerate(jobs):
            job.update(source="fixture.wav", source_hash="fixture", duration_us=1800_000_000,
                       speakers=voices, speaker_turns=turns, cues=cues, history=[{"text":"x"*1_000_000}])
            db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(job), job["id"]))
            value = {"snapshot":{"output_id":"episode","sample":False},"key":"legacy-fixture","decision":"approved"}
            db.execute("INSERT INTO artifacts VALUES(?,?,?)", (f"{i+1:032x}", job["id"], json.dumps(value)))
    monkeypatch.setattr("rss2vid_local.batch_library.snapshot", lambda *a: pytest.fail("No render plan in catalog"))
    monkeypatch.setattr("rss2vid_local.batch_library.voice_status",
                        lambda *a: pytest.fail("Summary reads must use persisted readiness, not speaker_readiness"))
    monkeypatch.setattr(store, "_audio_job", lambda *a: pytest.fail("No full effective edit draft in summary"))
    with store.connection() as db:
        plan = list(db.execute("EXPLAIN QUERY PLAN SELECT job_id FROM episode_status WHERE feed_key=?", (FEED,)))
    assert any("SEARCH" in row[3] and "INDEX" in row[3] for row in plan)
    start = time.monotonic()
    result = library(store, FEED)
    elapsed = time.monotonic()-start
    record_property("cold_catalog_seconds", elapsed)
    assert len(result["episodes"]) == 48
    assert all(row["status"] == "review" and row["version_check_required"] for row in result["episodes"])
    assert len(json.dumps(result)) < 100_000
    assert elapsed < 8, f"Cold 48-episode catalog took {elapsed:.2f}s (browser deadline is 15s)"


def icon_bytes(color):
    import io
    from PIL import Image
    output = io.BytesIO()
    Image.new("RGB",(24,24),color).save(output,format="PNG")
    return output.getvalue()


@pytest.mark.parametrize("saved_feed",[False,True])
def test_header_uses_confirmed_custom_show_icon_without_color_cache(tmp_path,monkeypatch,saved_feed):
    from rss2vid_local.images import save_image
    from rss2vid_local.library import library,remember_feed
    from rss2vid_local.profiles import confirm_rights,remember_branding
    store = Store(tmp_path)
    job = store.create(episode(1))
    job["brand"]["logo"] = save_image(store.job_dir(job["id"])/"assets",icon_bytes("red"))
    job["icon_mode"] = "custom"
    confirm_rights(store,FEED)
    remember_branding(store,job)
    if saved_feed:
        remember_feed(store,FEED,{"show":"Fixture podcast","artwork":"https://example.org/rss.png"})
    monkeypatch.setattr("rss2vid_local.intake.load_feed",lambda *a: pytest.fail("No network on header GET"))
    value = library(store)["shows"][0]
    assert value["has_artwork"]
    assert value["artwork_key"] == job["brand"]["logo"]
    from rss2vid_local.cover import save_cover
    from rss2vid_local.profiles import profile_dir
    from rss2vid_local.production import save_settings
    save_cover(profile_dir(store,FEED),icon_bytes("blue"))
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as client:
        response = client.get("/api/library/artwork",params={"feed":FEED})
        assert response.status_code == 200,response.text
        assert response.content == (store.job_dir(job["id"])/"assets"/job["brand"]["logo"]).read_bytes()
        save_settings(store,"show",FEED,0,{"icon_mode":"auto"})
        automatic = client.get("/api/library/artwork",params={"feed":FEED})
        assert automatic.status_code == 200,automatic.text
        assert automatic.content != response.content


@pytest.mark.parametrize("saved_feed",[False,True])
def test_header_reuses_automatic_rss_cache_from_older_jobs(tmp_path,monkeypatch,saved_feed):
    from rss2vid_local.cover import save_cover
    from rss2vid_local.library import library,remember_feed
    from rss2vid_local.profiles import confirm_rights
    store = Store(tmp_path)
    job = store.create(episode(1))
    confirm_rights(store,FEED)
    save_cover(store.job_dir(job["id"]),icon_bytes("blue"))
    if saved_feed:
        remember_feed(store,FEED,{"show":"Fixture podcast","artwork":"https://example.org/rss.png"})
    monkeypatch.setattr("rss2vid_local.intake.stream_download",lambda *a: pytest.fail("Reuse local RSS cache"))
    assert library(store)["shows"][0]["has_artwork"]
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as client:
        response = client.get("/api/library/artwork",params={"feed":FEED})
        assert response.status_code == 200,response.text
        from PIL import Image
        import io
        assert Image.open(io.BytesIO(response.content)).getpixel((0,0))[:3] == (0,0,255)


def test_automatic_icon_download_is_permissioned_explicit_and_bounded(tmp_path,monkeypatch):
    from rss2vid_local.library import library,remember_feed
    from rss2vid_local.profiles import confirm_rights,get_show_profile
    store = Store(tmp_path)
    remember_feed(store,FEED,{"show":"Fixture podcast","artwork":"https://example.org/rss.png"})
    calls = []
    def download(url,path,limit,timeout):
        calls.append((url,limit,timeout))
        path.write_bytes(icon_bytes("blue"))
    monkeypatch.setattr("rss2vid_local.intake.stream_download",download)
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        assert not library(store)["shows"][0]["has_artwork"]
        response = client.post("/api/library/artwork/resolve",json={"url":FEED})
        assert response.status_code == 200,response.text
        assert not response.json()["has_artwork"]
        assert not calls
        confirm_rights(store,FEED)
        before = get_show_profile(store,FEED)
        response = client.post("/api/library/artwork/resolve",json={"url":FEED})
        assert response.status_code == 200,response.text
        assert response.json()["has_artwork"]
        assert calls == [("https://example.org/rss.png",10*1024*1024,60)]
        assert client.get("/api/library/artwork",params={"feed":FEED}).status_code == 200
        client.post("/api/library/artwork/resolve",json={"url":FEED})
        assert len(calls) == 1
        assert get_show_profile(store,FEED) == before
        assert not store.list()


@pytest.mark.parametrize("mode",["none","custom"])
def test_header_does_not_substitute_rss_art_when_icon_is_off_or_custom_missing(tmp_path,monkeypatch,mode):
    from rss2vid_local.cover import save_cover
    from rss2vid_local.library import library
    from rss2vid_local.profiles import confirm_rights,_read,_write
    store = Store(tmp_path)
    job = store.create(episode(1))
    confirm_rights(store,FEED)
    with store.connection() as db:
        profile = _read(db,FEED)
        profile["icon_mode"] = mode
        _write(db,profile)
    save_cover(store.job_dir(job["id"]),icon_bytes("blue"))
    monkeypatch.setattr("rss2vid_local.intake.stream_download",lambda *a: pytest.fail("Respect selected icon mode"))
    assert not library(store)["shows"][0]["has_artwork"]
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/library/artwork",params={"feed":FEED}).status_code == 404


def test_optional_icon_network_failure_is_visible_without_breaking_local_library(tmp_path,monkeypatch):
    from rss2vid_local.library import remember_feed
    from rss2vid_local.profiles import confirm_rights
    store = Store(tmp_path)
    remember_feed(store,FEED,{"show":"Fixture podcast","artwork":"https://example.org/rss.png"})
    confirm_rights(store,FEED)
    def offline(*args):
        raise ValueError("Offline artwork fixture")
    monkeypatch.setattr("rss2vid_local.intake.stream_download",offline)
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        response = client.post("/api/library/artwork/resolve",json={"url":FEED})
        assert response.status_code == 200,response.text
        assert not response.json()["has_artwork"]
        assert "Offline artwork fixture" in response.json()["artwork_notice"]
        assert client.get("/api/library").status_code == 200
        assert client.get("/api/library/artwork",params={"feed":FEED}).status_code == 404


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
    job = store.create(episode(1),inherit_defaults=True)
    assert job["visual"]["preset"] == "margin_notes"
    assert job["visual"]["caption_size"] == "large"
    save_settings(store,"show",FEED,1,{"caption_size":None})
    assert store.get(job["id"])["visual"]["caption_size"] == "standard"
    set_offset(store,FEED,0,0)
    assert settings(Store(tmp_path),FEED)["offset"] == 0


def test_nonclassic_show_accent_is_not_replaced_by_legacy_brand_color(tmp_path):
    from rss2vid_local.models import Visual
    from rss2vid_local.profiles import remember_branding
    from rss2vid_local.production import save_settings
    store = Store(tmp_path)
    job = store.create(episode(1))
    job["visual"] = Visual(preset="studio_ring").model_dump()
    job["brand"]["accent"] = "#b11f4b"
    remember_branding(store,job)
    next_job = store.create(episode(2),inherit_defaults=True)
    assert next_job["visual"]["accent"]=="#83e6c2"
    save_settings(store,"app","",0,{"background":"#f4edd8","accent":"#b14022"})
    assert store.get(next_job["id"])["visual"]["background"]=="#101d27"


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


def test_unclustered_speech_requires_explicit_review_and_does_not_exclude_future_speech(tmp_path,monkeypatch):
    from rss2vid_local.models import Cue
    app = create_app(tmp_path,start_worker=False)
    store = app.state.store
    job = store.create(episode(1))
    job.update(source="fixture.wav",source_hash="fixture",duration_us=60_000_000,
               cues=[Cue(start_us=0,end_us=12_000_000,text="Unclustered speech.").model_dump()])
    store.save_pipeline(job)
    monkeypatch.setattr("rss2vid_local.catalog.refresh_missing",lambda *args:None)
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        url = f"/api/library/jobs/{job['id']}/unclustered"
        detail = f"/api/jobs/{job['id']}?editor=true"
        assert not client.get(detail).json()["speaker_readiness"]["ready"]
        response = client.post(f"/api/jobs/{job['id']}/render",
            json={"revision":job["revision"],"output_id":"episode","sample":False})
        assert response.status_code==400 and "Speaker review" in response.json()["detail"]
        assert client.post(url,json={"revision":0}).status_code==400
        assert client.post(url,json={"revision":0,"not_main":True}).status_code==400
        response = client.post(url,json={"revision":0,"not_main":True,"start_us":0,"end_us":12_000_000})
        assert response.status_code==200, response.text
        assert response.json()["speaker_readiness"]["ready"]
        changed = store.get(job["id"])
        changed["cues"].append(Cue(start_us=20_000_000,end_us=32_000_000,text="New uncovered voice.").model_dump())
        store.save_pipeline(changed)
        assert not client.get(detail).json()["speaker_readiness"]["ready"]
        assert client.post(url,json={"revision":0,"not_main":True}).status_code==409


@pytest.mark.parametrize("native_turns",[False,True])
@pytest.mark.parametrize("seconds",[18,36])
def test_unclustered_decision_is_bounded_preserves_other_unknown_turns_and_never_queues_fulls(tmp_path,monkeypatch,native_turns,seconds):
    from rss2vid_local.models import Cue, SpeakerTurn
    app = create_app(tmp_path,start_worker=False)
    store = app.state.store
    job = store.create(episode(1))
    job.update(source="fixture.wav",source_hash="fixture",duration_us=60_000_000,
               cues=[Cue(start_us=0,end_us=seconds*1_000_000,text="Several unassigned voices.").model_dump()],
               speaker_turns=[SpeakerTurn(start_us=0,end_us=seconds*1_000_000).model_dump()] if native_turns else [])
    store.save_pipeline(job)
    monkeypatch.setattr("rss2vid_local.catalog.refresh_missing",lambda *args:None)
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        url=f"/api/library/jobs/{job['id']}/unclustered"
        detail=f"/api/jobs/{job['id']}?editor=true"
        first=client.get(detail).json()
        assert first["speaker_readiness"]["unclustered_passages"]==[
            {"start_us":i,"end_us":min(seconds*1_000_000,i+12_000_000)} for i in range(0,seconds*1_000_000,12_000_000)]
        assert client.post(url,json={"revision":0,"not_main":True,"start_us":0,"end_us":36_000_000}).status_code==409
        for start in range(0,seconds*1_000_000,12_000_000):
            current=client.get(detail).json()
            response=client.post(url,json={"revision":current["revision"],"not_main":True,
                                          "start_us":start,"end_us":min(seconds*1_000_000,start+12_000_000)})
            assert response.status_code==200,response.text
            state=response.json()["speaker_readiness"]
            assert state["ready"]==(seconds*1_000_000-start<=12_000_000)
        assert client.get(detail).json()["speaker_readiness"]["unclustered_passages"]==[]
        assert not store.tasks(job["id"])
        assert not store.artifacts(job["id"])
        current=client.get(detail).json()
        decision=current["unclustered_decisions"][0]
        undone=client.post(url+"/undo",json={"revision":current["revision"],"speaker_id":decision["speaker_id"]})
        assert undone.status_code==200,undone.text
        assert not undone.json()["speaker_readiness"]["ready"]
        assert undone.json()["speaker_readiness"]["unclustered_passages"]==[{"start_us":0,"end_us":12_000_000}]
