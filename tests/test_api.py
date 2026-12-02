import json

from fastapi.testclient import TestClient
import pytest
from rss2vid_local.api import create_app
from rss2vid_local.models import file_hash
from rss2vid_local.pipeline import snapshot


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, start_worker=False)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.headers.update({"Origin": "http://127.0.0.1:8765"})
        yield client


def test_origin_and_host_boundaries(client):
    assert client.get("/api/jobs", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/api/jobs", headers={"Origin": "http://evil.example"}).status_code == 403


def test_local_reads_need_no_launch_token_or_cookie(client):
    client.headers.pop("Origin")
    assert client.get("/api/jobs").status_code == 200
    client.cookies.set("review_session", "old-session")
    assert client.get("/api/jobs").status_code == 200
    assert "set-cookie" not in client.get("/api/jobs").headers


def test_storage_diagnostics_are_explicit_cached_and_path_free(client, monkeypatch):
    from types import SimpleNamespace
    from rss2vid_local import storage_usage
    calls = []
    monkeypatch.setattr("rss2vid_local.api.capabilities", lambda: {})
    monkeypatch.setattr("shutil.disk_usage", lambda root: SimpleNamespace(free=12345))
    monkeypatch.setattr(storage_usage, "measure_usage", lambda root: calls.append(root) or {
        "state":"complete","bytes":123,"files":1,"excluded_links":0,"errors":0,
        "limited":False,"measured_at":1234567890})
    assert calls == []
    regular = client.get("/api/status").json()
    assert calls == [] and "storage" not in regular and regular["free_bytes"] == 12345
    detailed = client.get("/api/status?storage=true").json()
    assert detailed["storage"]["bytes"] == 123 and not detailed["storage"]["cached"]
    assert client.get("/api/status?storage=true").json()["storage"]["cached"]
    assert len(calls) == 1
    assert str(client.app.state.store.root) not in json.dumps(detailed)


def test_unavailable_drive_space_is_not_reported_as_zero(client, monkeypatch):
    monkeypatch.setattr("rss2vid_local.api.capabilities", lambda: {})
    def unavailable(root):
        raise OSError("Synthetic unavailable drive")
    monkeypatch.setattr("shutil.disk_usage", unavailable)
    value = client.get("/api/status").json()
    assert value["free_bytes"] is None and value["free_gib"] is None
    assert "Drive free space could not be read" in value["error"]


@pytest.mark.parametrize("headers", [
    {},
    {"Origin": "null"},
    {"Origin": "https://evil.example"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-site"},
])
def test_untrusted_mutations_are_blocked_without_auth(client, headers):
    client.headers.pop("Origin")
    episode = {"feed": "https://example.org/feed", "url": "https://example.org/a.mp3", "title": "Ep"}
    response = client.post("/api/jobs", headers=headers, json={"episode": episode, "rights_confirmed": True})
    assert response.status_code == 403
    assert client.app.state.store.list() == []


def test_browser_same_origin_mutation_without_origin_header(client):
    client.headers.pop("Origin")
    episode = {"feed": "https://example.org/feed", "url": "https://example.org/a.mp3", "title": "Ep"}
    response = client.post("/api/jobs", headers={"Sec-Fetch-Site": "same-origin"},
                           json={"episode": episode, "rights_confirmed": True})
    assert response.status_code == 200


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_cross_site_media_reads_without_origin_are_blocked(client, site):
    client.headers.pop("Origin")
    assert client.get("/api/jobs", headers={"Sec-Fetch-Site": site}).status_code == 403


def test_rights_and_revision_checks(client):
    episode = {"feed": "https://example.org/feed", "url": "https://example.org/a.mp3", "title": "Ep"}
    assert client.post("/api/jobs", json={"episode": episode, "rights_confirmed": False}).status_code == 400
    job = client.post("/api/jobs", json={"episode": episode, "rights_confirmed": True}).json()
    url = f"/api/jobs/{job['id']}"
    assert client.patch(url, json={"revision": 0, "title": "one"}).status_code == 200
    assert client.patch(url, json={"revision": 0, "title": "two"}).status_code == 409
    assert client.post(url + "/export", json={}).status_code == 400


def test_source_artifact_paths_are_managed(client):
    assert client.get("/api/jobs/not-an-id/source").status_code == 404
    assert client.get("/api/artifacts/missing/video.mp4").status_code == 404


def test_project_summaries_do_not_return_draft_history(client, monkeypatch):
    store = client.app.state.store
    job = store.create({"feed":"f","url":"u","title":"Library fixture"})
    job.update(duration_us=45_000_000, history=[{"text":"x"*1_000_000}])
    store.save_pipeline(job)
    original = store.list
    full_reads = []
    monkeypatch.setattr(store, "list", lambda: full_reads.append(True) or [])
    response = client.get("/api/jobs?summary=true")
    assert response.status_code == 200
    assert full_reads == [], "Summary must not materialize full drafts"
    assert response.json() == [{"id":job["id"], "title":job["title"],
                                "stage":job["stage"], "duration_us":45_000_000}]
    assert len(response.content) < 300
    monkeypatch.setattr(store, "list", original)
    assert client.get("/api/jobs").json()[0]["history"] == job["history"]


def test_bulk_job_read_yields_before_serializing_later_drafts(client, monkeypatch):
    import asyncio
    import time
    from fastapi.responses import StreamingResponse
    store = client.app.state.store
    rows = [{"id":f"{i:032x}", "history":[{"text":"x"*100_000}]} for i in range(12)]
    monkeypatch.setattr(store, "list", lambda: rows)
    endpoint = next(route.endpoint for route in client.app.routes
                    if getattr(route, "path", "") == "/api/jobs" and "GET" in route.methods)
    response = endpoint(summary=False)
    assert isinstance(response, StreamingResponse), "Bulk drafts must yield, not monopolize the GIL encoding one array"

    original = json.dumps
    encoded = []
    def observe(value, *args, **kwargs):
        if isinstance(value, dict) and value.get("id") in {row["id"] for row in rows}:
            encoded.append(value["id"])
        return original(value, *args, **kwargs)
    monkeypatch.setattr(json, "dumps", observe)

    async def consume():
        chunks = []
        async for chunk in response.body_iterator:
            chunks.append(chunk.decode() if isinstance(chunk, bytes) else chunk)
            if len(encoded) == 1:
                # Even a paused legacy bulk download must leave catalog reads independent.
                started = time.monotonic()
                catalog = await asyncio.to_thread(client.get, "/api/library")
                assert catalog.status_code == 200 and time.monotonic()-started < 2
        return json.loads("".join(chunks))
    assert asyncio.run(consume()) == rows
    assert encoded == [row["id"] for row in rows]


def test_concurrent_bulk_drafts_do_not_starve_catalog_scheduling(client, monkeypatch, record_property):
    import asyncio
    import time
    rows = [{"id":f"{i:032x}", "history":[{"text":"x"*2_000_000}]} for i in range(48)]
    monkeypatch.setattr(client.app.state.store, "list", lambda: rows)
    endpoint = next(route.endpoint for route in client.app.routes
                    if getattr(route, "path", "") == "/api/jobs" and "GET" in route.methods)

    async def exercise():
        gaps = []
        done = False
        async def heartbeat():
            previous = time.monotonic()
            while not done:
                await asyncio.sleep(.01)
                now = time.monotonic()
                gaps.append(now-previous)
                previous = now
        async def download():
            response = await asyncio.to_thread(endpoint, summary=False)
            if hasattr(response, "body_iterator"):
                async for _ in response.body_iterator:
                    pass
        async def catalog():
            scheduled = time.monotonic()+.02
            await asyncio.sleep(.02)
            result = await asyncio.to_thread(client.get, "/api/library")
            assert result.status_code == 200
            return time.monotonic()-scheduled
        pulse = asyncio.create_task(heartbeat())
        _, _, latency = await asyncio.gather(download(), download(), catalog())
        done = True
        await pulse
        return max(gaps), latency
    gap, latency = asyncio.run(exercise())
    record_property("bulk_catalog_latency_seconds", latency)
    record_property("bulk_max_scheduling_gap_seconds", gap)
    assert gap < .5, f"Bulk JSON encoding monopolized the GIL for {gap:.2f}s"
    assert latency < 1, f"Catalog delayed {latency:.2f}s by unrelated draft downloads"


def test_editor_read_omits_unused_history_without_deleting_it(client):
    store = client.app.state.store
    job = store.create({"feed":"f","url":"u","title":"Editor fixture"})
    job["history"] = [{"text":"x"*1_000_000}]
    store.save_pipeline(job)
    response = client.get(f"/api/jobs/{job['id']}?editor=true")
    assert response.status_code == 200
    assert "history" not in response.json()
    assert "voice_undo" in response.json()
    assert store.get(job["id"])["history"] == job["history"]
    assert client.get(f"/api/jobs/{job['id']}").json()["history"] == job["history"]


@pytest.mark.parametrize("detail", [False, True])
def test_job_reads_do_not_encode_large_drafts_on_the_event_loop(client, monkeypatch, detail):
    import asyncio
    import fastapi.routing
    store = client.app.state.store
    job = store.create({"feed":"f","url":"u","title":"Serialization fixture"})
    job["history"] = [{"cues":[{"text":"Synthetic speech","start_us":i} for i in range(1000)]}]
    store.save_pipeline(job)
    original = fastapi.routing.jsonable_encoder
    blocking = []
    def observe(value, *args, **kwargs):
        if isinstance(value, dict) and value.get("id") == job["id"] or isinstance(value, list):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                blocking.append(True)
        return original(value, *args, **kwargs)
    monkeypatch.setattr(fastapi.routing, "jsonable_encoder", observe)
    response = client.get(f"/api/jobs/{job['id']}" if detail else "/api/jobs")
    assert response.status_code == 200
    result = response.json() if detail else response.json()[0]
    assert result["history"] == job["history"]
    assert blocking == [], "Draft serialization must not block unrelated library requests"


def test_artifact_listing_reuses_only_request_local_range_checks(client, monkeypatch):
    from rss2vid_local import pipeline
    store = client.app.state.store
    job = store.create({"feed":"f","url":"u","title":"Range fixture"})
    job.update(source_hash="source",source="fixture.wav",duration_us=20_000_000)
    store.save_pipeline(job)
    full = snapshot(job,"episode",False)
    short = snapshot(job,"episode",True,0)
    for index in range(4):
        store.add_artifact(job["id"],{**full,"title":f"Old title {index}"},
                           store.job_dir(job["id"])/str(index),{})
    store.add_artifact(job["id"],short,store.job_dir(job["id"])/"sample",{})
    current = store.add_artifact(job["id"],full,store.job_dir(job["id"])/"current",{})
    calls = []
    def checked(*args):
        calls.append(args[1:])
        return snapshot(*args)
    monkeypatch.setattr(pipeline,"snapshot",checked)
    values = store.artifacts(job["id"])
    assert len(calls) == 2
    assert next(a for a in values if a["id"] == current["id"])["stale"] is False
    assert sum(a["stale"] for a in values) == 4
    job["title"] = "Changed after previous request"
    store.save_pipeline(job)
    assert all(a["stale"] for a in store.artifacts(job["id"]))
    assert len(calls) == 4


def test_approved_export_checks_actual_checksum(client):
    store = client.app.state.store
    job = store.create({"feed": "f", "url": "u", "guid": "g", "title": "Fixture"})
    job.update(source_hash="source", source="source.audio", duration_us=20_000_000)
    store.save_pipeline(job)
    snap = snapshot(job, "episode", False)
    directory = store.job_dir(job["id"]) / "outputs" / "fixture"
    directory.mkdir(parents=True)
    file = directory / "video.mp4"
    file.write_bytes(b"video fixture")
    a = store.add_artifact(job["id"], snap, directory, {"video.mp4": file_hash(file)})
    assert client.post(f"/api/artifacts/{a['id']}/decision", json={"decision":"approved"}).status_code == 200
    assert client.post(f"/api/jobs/{job['id']}/export", json={}).status_code == 200
    file.write_bytes(b"corrupt")
    assert client.post(f"/api/jobs/{job['id']}/export", json={}).status_code == 400


def test_request_limit(client):
    response = client.post("/api/jobs", content=b"x" * (12 * 1024 * 1024 + 1))
    assert response.status_code == 413


def test_recovery_and_cancel_preserve_completed_state(client):
    store = client.app.state.store
    job = store.create({"feed":"f","url":"u","title":"Fixture"})
    queued = store.enqueue(job["id"], "download", {})
    store.claim()
    store.recover()
    assert store.tasks(job["id"])[0]["status"] == "interrupted"
    store.enqueue(job["id"], "download", {})
    store.cancel(job["id"])
    assert store.tasks(job["id"])[0]["status"] == "cancelled"
    assert store.get(job["id"])["stage"] == "Selected"


def test_custom_samples_keep_recorded_range_and_final_approval(client):
    import json
    from rss2vid_local.models import Cue, Speaker, Visual
    store = client.app.state.store
    value = store.create({"feed":"f","url":"u","title":"Sample fixture"})
    identity = "a"*32
    value.update(source="fixture.wav",source_hash="source",duration_us=90_000_000,
        speakers=[Speaker(id=identity,label="Speaker 1").model_dump()],
        visual=Visual(featured=[identity]).model_dump(),
        cues=[Cue(start_us=20_000_000,end_us=30_000_000,text="Speaking.").model_dump()])
    store.save_pipeline(value)
    url = f"/api/jobs/{value['id']}"
    assert client.get(url+"/sample-window").json() == {"start_us":20_000_000,"end_us":30_000_000}
    final = snapshot(value,"episode",False)
    directory = store.job_dir(value["id"])/"outputs"/"final"
    directory.mkdir(parents=True)
    file = directory/"video.mp4"
    file.write_bytes(b"controlled fixture")
    artifact = store.add_artifact(value["id"],final,directory,{"video.mp4":file_hash(file)})
    store.decide(artifact["id"],"approved","")
    response = client.post(url+"/render",json={"revision":value["revision"],"output_id":"episode",
        "sample":True,"sample_start_us":45_000_000,"sample_duration_us":6_000_000})
    assert response.status_code == 200
    with store.connection() as db:
        snap = json.loads(db.execute("SELECT input FROM tasks WHERE id=?",
                          (response.json()["task_id"],)).fetchone()[0])["snapshot"]
    assert (snap["start_us"],snap["end_us"]) == (45_000_000,51_000_000)
    sample_dir = store.job_dir(value["id"])/"outputs"/"sample"
    sample_dir.mkdir()
    sample = store.add_artifact(value["id"],snap,sample_dir,{})
    assert not store.artifact(sample["id"])["stale"]
    assert store.artifact(artifact["id"])["decision"] == "approved"
    assert not store.artifact(artifact["id"])["stale"]
    store.export(value["id"])
    assert client.post(url+"/render",json={"revision":value["revision"],"output_id":"episode",
        "sample":False,"sample_start_us":45_000_000}).status_code == 400
    store.cancel(value["id"])
    edited = client.patch(url,json={"revision":value["revision"],"speakers":[
        {**value["speakers"][0],"not_main":True}]}).json()
    assert edited["visual"]["featured"] == [identity]  # Legacy order is not a visibility gate.
    assert edited["speakers"][0]["not_main"]
    assert len(edited["speaker_summaries"]) == 1


def audition_job(client):
    import math
    import struct
    import wave
    store=client.app.state.store
    value=store.create({"feed":"fixture","url":"fixture","title":"Audio audition"})
    path=store.job_dir(value["id"])/"fixture.wav"
    with wave.open(str(path),"wb") as output:
        output.setnchannels(1);output.setsampwidth(2);output.setframerate(16000)
        output.writeframes(b"".join(struct.pack("<h",round(2000*math.sin(2*math.pi*(220 if i<160000 else 440)*i/16000)))
                                  for i in range(320000)))
    value.update(source=path.name,source_hash=file_hash(path),duration_us=20_000_000)
    store.save_pipeline(value)
    return value,path


@pytest.mark.integration
def test_audition_returns_exact_bounded_audio_without_editing_job_or_main_source(client):
    import io
    import wave
    value,path=audition_job(client)
    url=f"/api/jobs/{value['id']}/audition?start_us=12000000&end_us=14000000"
    response=client.get(url)
    assert response.status_code==200
    assert response.headers["content-type"].startswith("audio/wav")
    with wave.open(io.BytesIO(response.content),"rb") as audio:
        assert audio.getnframes()==32000
        assert audio.getframerate()==16000
        assert audio.getnchannels()==1
        actual=audio.readframes(audio.getnframes())
    with wave.open(str(path),"rb") as original:
        original.setpos(192000)
        assert actual==original.readframes(32000)
    assert client.get(url).content==response.content
    assert client.app.state.store.get(value["id"])==value
    assert file_hash(path)==value["source_hash"]
    assert client.app.state.store.tasks(value["id"])==[]


@pytest.mark.integration
def test_audition_rejects_remote_origin_unbounded_ranges_and_changed_source(client):
    value,path=audition_job(client)
    url=f"/api/jobs/{value['id']}/audition"
    assert client.get(url+"?start_us=100&end_us=100").status_code==400
    assert client.get(url+"?start_us=0&end_us=31000000").status_code==400
    assert client.get(url+"?start_us=0&end_us=1000000",headers={"Origin":"https://evil.example"}).status_code==403
    client.headers.pop("Origin")
    assert client.get(url+"?start_us=0&end_us=1000000").status_code==403
    assert client.get(url+"?start_us=0&end_us=1000000",headers={"Sec-Fetch-Site":"none"}).status_code==403
    client.headers.update({"Sec-Fetch-Site":"same-origin"})
    assert client.get(url+"?start_us=0&end_us=1000000").status_code==200
    path.write_bytes(b"changed source")
    response=client.get(url+"?start_us=0&end_us=1000000")
    assert response.status_code==400
    assert "changed" in response.json()["detail"].lower()
