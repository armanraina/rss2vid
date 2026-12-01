import copy
import json

import pytest
from fastapi.testclient import TestClient

from rss2vid_local import voice_matching as voices
from rss2vid_local.api import create_app
from rss2vid_local.models import Speaker
from rss2vid_local.profiles import add_person, assign_person, get_show_profile, replace_assignment
from rss2vid_local.store import Conflict, Store
from rss2vid_local.worker import _run_task
from test_profiles import FEED, job, picture
from test_voice_matching import evidence, host_fixture, allow_reuse, mapped, synthetic_analysis


def human_sample(store, person, guid):
    source = mapped(store, guid, person)
    identity = source["speakers"][0]["id"]
    source.update(source="source.wav", source_hash="a"*64, duration_us=12_000_000,
                  speaker_turns=[{"id":"e"*32, "speaker_id":identity, "start_us":0,
                                  "end_us":12_000_000, "confirmed":True}])
    store.save_pipeline(source)
    (store.job_dir(source["id"]) / "source.wav").write_bytes(b"synthetic; never decoded")
    return source, {"person_id":person["id"], "job_id":source["id"],
                    "speaker_id":identity, "revision":source["revision"]}


def test_people_setup_is_bounded_read_only_and_only_offers_human_confirmed_hosts(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, guest, current = host_fixture(store, include_guest=True)
    allow_reuse(store, host)
    second = add_person(store, FEED, "Second host", picture(), True)
    former = add_person(store, FEED, "Second former guest", picture(), True)
    profile = get_show_profile(store, FEED)
    voices.set_host_settings(store, FEED, profile["revision"], True, recurring_hosts=[host["id"], second["id"]])
    _, selection = human_sample(store, second, "human-second")
    # Even a strong saved former guest remains manually available but never a host default.
    before = copy.deepcopy(store.get(current["id"]))
    monkeypatch.setattr(voices, "analyze", lambda *a, **k: pytest.fail("metadata read decoded audio"))
    setup = voices.host_setup(store, FEED)
    assert {h["person_id"] for h in setup["hosts"]} == {host["id"], second["id"]}
    assert {p["id"] for p in get_show_profile(store, FEED)["people"]} == {
        host["id"], second["id"], guest["id"], former["id"]}
    status = next(h for h in setup["hosts"] if h["person_id"] == second["id"])
    assert status["status"] == "setup_required"
    assert {k:status["candidates"][0][k] for k in selection} == selection
    assert "vectors" not in str(setup) and store.get(current["id"]) == before
    assert store.tasks(selection["job_id"]) == []


def test_setup_captures_selected_example_once_and_permission_survives_reload(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    voices.forget_reference(store, FEED, voices.describe(store, job(store, "probe"))["references"][0]["id"])
    source, sample = human_sample(store, host, "human")
    revision = get_show_profile(store, FEED)["revision"]
    with pytest.raises(ValueError, match="allow"):
        voices.queue_host_setup(store, FEED, revision, [sample])
    response = voices.queue_host_setup(store, FEED, revision, [sample], consent=True)
    assert len(response["task_ids"]) == 1
    assert voices.host_setup(store, FEED)["hosts"][0]["status"] == "initializing"
    with pytest.raises(Conflict, match="queued"):
        voices.queue_host_setup(store, FEED, revision, [sample], consent=True)

    def analyze(store, job, progress, **kwargs):
        voices.remember_reference(store, job, kwargs["speaker_id"], evidence([1.,0.,0.]),
                                  consent=kwargs["consent"], profile_revision=kwargs["profile_revision"])
    monkeypatch.setattr(voices, "analyze", analyze)
    task = store.claim()
    _run_task(store.root, task["id"])
    reloaded = Store(tmp_path)
    assert voices.host_setup(reloaded, FEED)["hosts"][0]["status"] == "ready"
    assert voices.queue_host_setup(reloaded, FEED, revision, [sample], consent=True)["task_ids"] == []
    assert get_show_profile(reloaded, FEED)["revision"] == revision
    assert {t["kind"] for t in store.tasks(source["id"])} == {"voice-reference"}


def test_setup_rejects_stale_sample_and_queued_permission_changes(tmp_path):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    source, sample = human_sample(store, host, "human")
    revision = get_show_profile(store, FEED)["revision"]
    with pytest.raises(Conflict, match="sample changed"):
        voices.queue_host_setup(store, FEED, revision, [{**sample, "revision":0}], consent=True)
    with store.connection() as db:
        db.execute("DELETE FROM voice_references")
    voices.queue_host_setup(store, FEED, revision, [sample], consent=True)
    voices.set_host_settings(store, FEED, revision, False)
    task = store.claim()
    with pytest.raises(Conflict, match="permissions"):
        _run_task(store.root, task["id"])
    assert voices.describe(store, source)["references"] == []


def test_existing_episode_comparison_uses_current_cache_and_deduplicates_task_and_evidence(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    voices.cache_evidence(store, current, "c"*32, evidence([1.,0.,0.]))
    calls = []
    synthetic_analysis(monkeypatch, {"d"*32:[0.,0.,1.]}, calls)
    first = voices.queue_host_comparison(store, current["id"], current["revision"])
    assert voices.queue_host_comparison(store, current["id"], current["revision"]) == first
    assert voices.describe(store, current)["comparison"]["status"] == "queued"
    task = store.claim()
    _run_task(store.root, task["id"])
    assigned = store.get(current["id"])
    assert assigned["speakers"][0]["person_id"] == host["id"]
    assert not assigned["speakers"][1]["person_id"]
    assert calls == [{"group_ids":["d"*32],"pool_short":True}]
    assert voices.queue_host_comparison(store, assigned["id"], assigned["revision"])["status"] == "complete"
    assert len(store.tasks(current["id"])) == 1


def test_changed_references_retry_abstention_without_reextracting_and_undo_sticks(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[0.,1.,0.], "d"*32:[0.,0.,1.]}, calls)
    first = voices.reuse_hosts(store, current, lambda *a: None)
    assert not any(g["person_id"] for g in first["speakers"])
    assert voices.reuse_hosts(store, first, lambda *a: None) == first
    second = add_person(store, FEED, "Second host", picture(), True)
    previous = mapped(store, "second-source", second)
    voices.remember_reference(store, previous, previous["speakers"][0]["id"], evidence([0.,1.,0.]), consent=True)
    profile = get_show_profile(store, FEED)
    voices.set_host_settings(store, FEED, profile["revision"], True, recurring_hosts=[host["id"],second["id"]])
    second_pass = voices.reuse_hosts(store, first, lambda *a: None)
    assert second_pass["speakers"][0]["person_id"] == second["id"]
    assert len(calls) == 1
    undone = replace_assignment(store, current["id"], second_pass["revision"], "c"*32, undo=True)
    reference = voices.describe(store, undone)["references"][0]["id"]
    voices.forget_reference(store, FEED, reference)
    final = voices.reuse_hosts(store, undone, lambda *a: None)
    assert not final["speakers"][0]["person_id"]
    assert len(calls) == 1


def test_two_hosts_two_former_guests_and_new_unknown_only_hosts_can_suggest(tmp_path):
    store = Store(tmp_path)
    host, guest, current = host_fixture(store, include_guest=True)
    second = add_person(store, FEED, "Second host", picture(), True)
    former = add_person(store, FEED, "Second former guest", picture(), True)
    for person, vector in [(second,[0.,0.,1.,0.,0.]), (former,[0.,0.,0.,1.,0.])]:
        previous = mapped(store, person["id"], person)
        voices.remember_reference(store, previous, previous["speakers"][0]["id"], evidence(vector), consent=True)
    profile = get_show_profile(store, FEED)
    voices.set_host_settings(store, FEED, profile["revision"], True, recurring_hosts=[host["id"],second["id"]])
    # Replace initial 3D examples with five orthogonal synthetic voices.
    with store.connection() as db:
        for row in db.execute("SELECT id,person_id,data FROM voice_references").fetchall():
            if row["person_id"] in (host["id"], guest["id"]):
                data = json.loads(row["data"])
                data.update(evidence([1.,0.,0.,0.,0.] if row["person_id"] == host["id"] else [0.,1.,0.,0.,0.]))
                db.execute("UPDATE voice_references SET data=? WHERE id=?", (json.dumps(data),row["id"]))
    current["speakers"] = [Speaker(id=c*32, label=f"Speaker {i}").model_dump() for i,c in enumerate("12345")]
    current["speaker_turns"] = []
    store.save_pipeline(current)
    for i, group in enumerate(current["speakers"]):
        voices.cache_evidence(store, current, group["id"], evidence([float(j == i) for j in range(5)]))
    state = voices.describe(store, current)
    assert {s["person_id"] for s in state["suggestions"]} == {host["id"], second["id"]}
    # A guest reference still acts as a competing alternative, never a hidden automatic host match.
    assert voices.best_match(evidence([.71,.70,0.,0.,0.]), [
        {"person_id":host["id"], "vectors":[[1.,0.,0.,0.,0.]]},
        {"person_id":guest["id"], "vectors":[[0.,1.,0.,0.,0.]]}], automatic=True) is None
    assigned = voices.reuse_hosts(store, current, lambda *a: None)
    assert [g["person_id"] for g in assigned["speakers"]] == [host["id"],"",second["id"],"",""]
    manually_mapped = assign_person(store, current["id"], assigned["revision"], "2"*32, guest["id"])
    assert manually_mapped["speakers"][1]["person_id"] == guest["id"]
    for guid in ("second-new-episode", "third-new-episode"):
        reloaded = Store(tmp_path)
        following = job(reloaded, guid)
        following["speakers"] = copy.deepcopy(current["speakers"])
        reloaded.save_pipeline(following)
        for i, group in enumerate(following["speakers"]):
            voices.cache_evidence(reloaded, following, group["id"], evidence([float(j == i) for j in range(5)]))
        reused = voices.reuse_hosts(reloaded, following, lambda *a: None)
        assert [g["person_id"] for g in reused["speakers"]] == [host["id"],"",second["id"],"",""]


def test_comparison_preserves_manual_edit_during_analysis(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, guest, current = host_fixture(store, include_guest=True)
    allow_reuse(store, host)
    def analyze(store, value, progress, **kwargs):
        voices.cache_evidence(store, value, "c"*32, evidence([1.,0.,0.]))
        assign_person(store, value["id"], value["revision"], "c"*32, guest["id"])
    monkeypatch.setattr(voices, "analyze", analyze)
    with pytest.raises(Conflict, match="manual edits"):
        voices.reuse_hosts(store, current, lambda *a: None)
    assert store.get(current["id"])["speakers"][0]["person_id"] == guest["id"]


def test_stale_reference_status_and_missing_evidence_never_decode_or_queue(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    with store.connection() as db:
        row = db.execute("SELECT id,data FROM voice_references").fetchone()
        data = json.loads(row["data"])
        data["fingerprint"] = "stale"
        db.execute("UPDATE voice_references SET data=? WHERE id=?", (json.dumps(data), row["id"]))
    monkeypatch.setattr(voices, "analyze", lambda *a, **k: pytest.fail("stale references must abstain"))
    setup = voices.host_setup(store, FEED)["hosts"][0]
    assert setup["usable_reference_count"] == 0 and setup["invalid_reasons"] == ["source_changed"]
    assert setup["status"] == "missing_clean_evidence"
    assert voices.describe(store, current)["comparison"]["status"] == "setup_required"
    with pytest.raises(ValueError, match="People"):
        voices.queue_host_comparison(store, current["id"], current["revision"])
    assert voices.reuse_hosts(store, current, lambda *a: None) == current
    assert store.tasks(current["id"]) == []


def test_get_setup_never_enqueues_and_post_comparison_only_queues_local_work(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    monkeypatch.setattr(voices, "analyze", lambda *a, **k: pytest.fail("route must only enqueue"))
    with TestClient(create_app(tmp_path,start_worker=False), base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        assert client.get("/api/shows/hosts/setup", params={"feed":FEED}).status_code == 200
        assert client.get(f"/api/jobs/{current['id']}").status_code == 200
        assert store.tasks(current["id"]) == []
        response = client.post(f"/api/jobs/{current['id']}/hosts/compare", json={"revision":current["revision"]})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "queued"
    assert {t["kind"] for t in store.tasks(current["id"])} == {"voice-match"}


def test_reference_never_trains_on_inferred_host(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    synthetic_analysis(monkeypatch, {"c"*32:[1.,0.,0.]}, [])
    assigned = voices.reuse_hosts(store, current, lambda *a: None)
    with pytest.raises(ValueError, match="human-confirmed"):
        voices.remember_reference(store, assigned, "c"*32, evidence([1.,0.,0.]), consent=True)


def test_host_flag_changes_retry_cached_abstention_but_never_promote_former_guest_by_default(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, guest, current = host_fixture(store, include_guest=True)
    allow_reuse(store, host)
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[0.,1.,0.], "d"*32:[0.,0.,1.]}, calls)
    first = voices.reuse_hosts(store, current, lambda *a: None)
    assert not any(g["person_id"] for g in first["speakers"])
    profile = get_show_profile(store, FEED)
    voices.set_host_settings(store, FEED, profile["revision"], True, recurring_hosts=[host["id"],guest["id"]])
    updated = voices.reuse_hosts(store, first, lambda *a: None)
    assert updated["speakers"][0]["person_id"] == guest["id"]
    assert len(calls) == 1


def test_operational_failure_can_retry_explicitly_without_get_scheduling(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    def failed(*args, **kwargs):
        raise RuntimeError("local model temporarily unavailable")
    monkeypatch.setattr(voices, "analyze", failed)
    with pytest.raises(RuntimeError, match="temporarily"):
        voices.reuse_hosts(store, current, lambda *a: None)
    assert voices.describe(store, store.get(current["id"]))["comparison"]["status"] == "eligible"
    assert store.tasks(current["id"]) == []
    synthetic_analysis(monkeypatch, {"c"*32:[1.,0.,0.]}, [])
    updated = voices.reuse_hosts(store, store.get(current["id"]), lambda *a: None)
    assert updated["speakers"][0]["person_id"] == host["id"]


def test_inconsistent_reference_windows_are_rejected_without_storage(tmp_path):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    previous = mapped(store, "noisy-human", host)
    with pytest.raises(voices.InsufficientVoice, match="consistent clean"):
        voices.remember_reference(store, previous, previous["speakers"][0]["id"],
                                  {"model":voices.MODEL, "seconds":12,
                                   "vectors":[[1.,0.,0.],[0.,1.,0.]]}, consent=True)
    with store.connection() as db:
        assert db.execute("SELECT count(*) FROM voice_references").fetchone()[0] == 1


def test_prequeued_comparison_abstains_when_reference_or_episode_changes(tmp_path):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    voices.queue_host_comparison(store, current["id"], current["revision"])
    reference = voices.describe(store, current)["references"][0]["id"]
    voices.forget_reference(store, FEED, reference)
    task = store.claim()
    with pytest.raises(Conflict, match="references changed"):
        _run_task(store.root, task["id"])
    assert not any(g["person_id"] for g in store.get(current["id"])["speakers"])


def test_comparison_work_is_bounded_even_for_many_unresolved_groups(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    current["speakers"] = [Speaker(id=f"{i:032x}",label=f"Speaker {i}").model_dump() for i in range(40)]
    current["speaker_turns"] = []
    store.save_pipeline(current)
    calls = []
    synthetic_analysis(monkeypatch, {}, calls)
    first = voices.reuse_hosts(store, current, lambda *a: None)
    assert len(calls[0]["group_ids"]) == voices.MAX_COMPARISON_GROUPS
    voices.reuse_hosts(store, first, lambda *a: None)
    assert len(calls[1]["group_ids"]) == 8
    assert voices.describe(store, store.get(current["id"]))["comparison"]["status"] == "complete"


def test_reference_survives_bookkeeping_but_not_acoustic_span_edits_and_legacy_is_compatible(tmp_path):
    from rss2vid_local.models import digest
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    source, sample = human_sample(store, host, "human")
    voices.remember_reference(store, source, sample["speaker_id"], evidence([1.,0.,0.]), consent=True)
    changed = copy.deepcopy(source)
    changed["speaker_turns"][0].update(id="f"*32, confirmed=False)
    store.save_pipeline(changed)
    refs = voices.describe(store, current)["references"]
    assert all(r["usable"] for r in refs)
    changed["speaker_turns"][0]["end_us"] -= 1_000_000
    store.save_pipeline(changed)
    assert any(r["reason"] == "source_changed" for r in voices.describe(store, current)["references"])
    # Existing still-current consented references must not require migration/re-enrollment.
    with store.connection() as db:
        row = db.execute("SELECT id,data FROM voice_references WHERE job_id=?", (source["id"],)).fetchone()
        data = json.loads(row["data"])
        data["fingerprint"] = digest([changed["source_hash"],voices.MODEL,sample["speaker_id"],
                                      changed["speaker_turns"]])
        db.execute("UPDATE voice_references SET data=? WHERE id=?", (json.dumps(data),row["id"]))
    assert all(r["usable"] for r in voices.describe(store, current)["references"])


def test_failed_capture_exposes_actionable_people_status_without_repeating_work(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    with store.connection() as db:
        db.execute("DELETE FROM voice_references")
    _, sample = human_sample(store, host, "human")
    revision = get_show_profile(store, FEED)["revision"]
    voices.queue_host_setup(store, FEED, revision, [sample], consent=True)
    def silent(*args, **kwargs):
        raise voices.InsufficientVoice("Voice window is near-silent")
    monkeypatch.setattr(voices, "analyze", silent)
    task = store.claim()
    with pytest.raises(voices.InsufficientVoice, match="near-silent"):
        _run_task(store.root, task["id"])
    status = voices.host_setup(store, FEED)["hosts"][0]
    assert status["status"] == "missing_clean_evidence"
    assert status["last_capture"] == {"task_id":task["id"], "status":"failed"}
    assert "wait for more confirmed speech" in status["reason"]
    assert len(store.tasks(sample["job_id"])) == 1
