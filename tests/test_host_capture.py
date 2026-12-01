import json

import pytest
from fastapi.testclient import TestClient

from rss2vid_local import voice_matching as voices
from rss2vid_local.api import create_app
from rss2vid_local.profiles import add_person, assign_person, get_show_profile
from rss2vid_local.store import Conflict, Store
from rss2vid_local.worker import _run_task
from test_host_setup import human_sample
from test_profiles import FEED, picture
from test_voice_matching import allow_reuse, evidence, host_fixture


def enable_capture(store):
    profile = get_show_profile(store, FEED)
    return voices.queue_host_setup(store, FEED, profile["revision"], [], consent=True, persist_consent=True)


def capture_stub(monkeypatch, calls):
    def analyze(store, value, progress, **kwargs):
        calls.append(kwargs)
        voices.remember_reference(store, value, kwargs["speaker_id"], evidence([1.,0.,0.]),
                                  consent=kwargs["consent"], profile_revision=kwargs["profile_revision"])
    monkeypatch.setattr(voices, "analyze", analyze)


def empty_references(store):
    with store.connection() as db:
        db.execute("DELETE FROM voice_references")


def test_people_reference_list_and_revision_guarded_anchorless_delete(tmp_path):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    enable_capture(store)
    with TestClient(create_app(tmp_path,start_worker=False), base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        status = client.get("/api/shows/hosts/setup",params={"feed":FEED}).json()
        reference = status["hosts"][0]["references"][0]
        assert {"id","title","seconds","usable","reason"}.issubset(reference)
        assert reference["usable"]
        path = "/api/shows/hosts/references/" + reference["id"]
        assert client.request("DELETE",path,json={"feed":FEED,"revision":0}).status_code == 409
        other = "https://example.org/other"
        assert client.request("DELETE",path,json={"feed":other,"revision":0}).status_code == 400
        response = client.request("DELETE",path,json={"feed":FEED,"revision":status["revision"]})
        assert response.status_code == 200,response.text
        removed = response.json()
        assert removed["revision"] == status["revision"]+1
        assert removed["hosts"][0]["references"] == []
        assert removed["hosts"][0]["auto_capture_suppressed"]
    source, sample = human_sample(store, host, "after-delete")
    assign_person(store, source["id"], source["revision"], sample["speaker_id"], host["id"])
    assert store.tasks(source["id"]) == []


def test_persistent_consent_does_not_scan_history_and_normal_assignment_captures_once(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    empty_references(store)
    old, sample = human_sample(store, host, "already-human")
    assert not get_show_profile(store, FEED)["host_fingerprint_consent"]
    enabled = enable_capture(store)
    assert enabled["host_fingerprint_consent"] and enabled["task_ids"] == []
    assert store.tasks(old["id"]) == []  # Consent never scans historical recordings.
    reloaded = Store(tmp_path)
    assert get_show_profile(reloaded, FEED)["host_fingerprint_consent"]
    assign_person(reloaded, old["id"], old["revision"], sample["speaker_id"], host["id"])
    calls = []
    capture_stub(monkeypatch, calls)
    task = reloaded.claim()
    assert task["kind"] == "voice-reference"
    assert json.loads(task["input"])["automatic_host_capture"]
    _run_task(reloaded.root, task["id"])
    assert voices.host_setup(reloaded, FEED)["hosts"][0]["status"] == "ready"
    for guid in ("second", "third"):
        future, choice = human_sample(reloaded, host, guid)
        assign_person(reloaded, future["id"], future["revision"], choice["speaker_id"], host["id"])
        assert reloaded.tasks(future["id"]) == []
    assert len(calls) == 1


def test_matching_and_reuse_permissions_do_not_imply_fingerprint_consent(tmp_path):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    empty_references(store)
    source, sample = human_sample(store, host, "unconsented")
    assign_person(store, source["id"], source["revision"], sample["speaker_id"], host["id"])
    assert store.tasks(source["id"]) == []
    assert not get_show_profile(store, FEED)["host_fingerprint_consent"]


def test_people_consent_endpoint_revokes_without_changing_other_opt_ins(tmp_path):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    with TestClient(create_app(tmp_path,start_worker=False), base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        before = get_show_profile(store, FEED)
        result = client.post("/api/shows/hosts/setup", json={
            "feed":FEED,"revision":before["revision"],"consent":True,"persist_consent":True})
        assert result.status_code == 200,result.text
        assert result.json()["revision"] == before["revision"]+1
        assert result.json()["host_fingerprint_consent"]
        response = client.post("/api/shows/hosts/fingerprint-consent",json={
            "feed":FEED,"revision":result.json()["revision"],"enabled":False})
        assert response.status_code == 200,response.text
        assert not response.json()["host_fingerprint_consent"]
        profile = get_show_profile(store, FEED)
        assert profile["voice_matching_enabled"] and profile["auto_reuse_hosts_enabled"]
        assert profile["people"] == before["people"]


def test_two_human_assignments_coalesce_safely_around_queued_work(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    second = add_person(store, FEED, "Second host", picture(), True)
    profile = get_show_profile(store, FEED)
    voices.set_host_settings(store, FEED, profile["revision"], True, recurring_hosts=[host["id"],second["id"]])
    empty_references(store)
    enable_capture(store)
    current.update(source="source.wav",source_hash="a"*64)
    store.save_pipeline(current)
    (store.job_dir(current["id"])/"source.wav").write_bytes(b"synthetic; never decoded")
    first = assign_person(store, current["id"], current["revision"], "c"*32, host["id"])
    second_mapping = assign_person(store, current["id"], first["revision"], "d"*32, second["id"])
    assert len(store.tasks(current["id"])) == 1
    calls = []
    capture_stub(monkeypatch, calls)
    task = store.claim()
    _run_task(store.root, task["id"])  # Unrelated second human mapping changed the job revision.
    voices.reconcile_host_captures(store)
    following = store.claim()
    _run_task(store.root, following["id"])
    assert len(calls) == 2
    assert all(h["status"] == "ready" for h in voices.host_setup(store, FEED)["hosts"])
    assert store.get(current["id"])["revision"] == second_mapping["revision"]
    voices.reconcile_host_captures(store)
    assert store.claim() is None


def test_manual_correction_during_capture_abstains_and_new_human_evidence_can_initialize(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, guest, _ = host_fixture(store, include_guest=True)
    allow_reuse(store, host)
    empty_references(store)
    enable_capture(store)
    source, sample = human_sample(store, host, "human")
    assigned = assign_person(store, source["id"], source["revision"], sample["speaker_id"], host["id"])
    def correct_during_capture(store, value, progress, **kwargs):
        assign_person(store,value["id"],value["revision"],sample["speaker_id"],guest["id"])
        voices.remember_reference(store,value,sample["speaker_id"],evidence([1.,0.,0.]),
                                  consent=True,profile_revision=kwargs["profile_revision"])
    monkeypatch.setattr(voices,"analyze",correct_during_capture)
    task = store.claim()
    _run_task(store.root,task["id"])
    assert voices.host_setup(store, FEED)["hosts"][0]["initialization"]["status"] == "waiting"
    assert store.get(assigned["id"])["speakers"][0]["person_id"] == guest["id"]
    future, choice = human_sample(store, host, "next-human")
    assign_person(store,future["id"],future["revision"],choice["speaker_id"],host["id"])
    assert len(store.tasks(future["id"])) == 1
    assert voices.host_setup(store, FEED)["hosts"][0]["status"] == "initializing"


def test_persistent_consent_revocation_invalidates_queued_capture(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    empty_references(store)
    enable_capture(store)
    source, sample = human_sample(store, host, "human")
    assign_person(store,source["id"],source["revision"],sample["speaker_id"],host["id"])
    profile = get_show_profile(store, FEED)
    voices.set_capture_consent(store, FEED, profile["revision"], False)
    monkeypatch.setattr(voices,"analyze",lambda *a,**k: pytest.fail("revoked capture decoded audio"))
    task = store.claim()
    with pytest.raises(Conflict,match="permissions"):
        _run_task(store.root,task["id"])
    assert voices.host_setup(store, FEED)["hosts"][0]["references"] == []


def test_new_explicit_people_setup_can_restore_deleted_host_but_consent_only_cannot(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    enable_capture(store)
    setup = voices.host_setup(store, FEED)
    voices.forget_reference(store, FEED, setup["hosts"][0]["references"][0]["id"], revision=setup["revision"])
    enable_capture(store)
    assert voices.host_setup(store, FEED)["hosts"][0]["auto_capture_suppressed"]
    source, sample = human_sample(store, host, "explicit-replacement")
    profile = get_show_profile(store, FEED)
    result = voices.queue_host_setup(store, FEED, profile["revision"], [sample], consent=True)
    assert result["revision"] == profile["revision"]+1
    assert not voices.host_setup(store, FEED)["hosts"][0]["auto_capture_suppressed"]
    capture_stub(monkeypatch, [])
    task = store.claim()
    _run_task(store.root,task["id"])
    assert voices.host_setup(store, FEED)["hosts"][0]["status"] == "ready"


def test_automatic_capture_never_enrolls_inferred_samples(tmp_path):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    enable_capture(store)
    empty_references(store)
    current.update(source="source.wav",source_hash="a"*64)
    group = current["speakers"][0]
    group.update(person_id=host["id"],confirmed=True,portrait_confirmed=True,portrait=host["portrait"])
    current["host_reuse"] = {"assignments":{group["id"]:{"person_id":host["id"]}}}
    store.save_pipeline(current)
    (store.job_dir(current["id"])/"source.wav").write_bytes(b"synthetic")
    voices.request_host_capture(store,current,group["id"],host["id"])
    assert store.tasks(current["id"]) == []


def test_pending_human_request_waits_for_busy_job_without_get_triggered_work(tmp_path):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    empty_references(store)
    enable_capture(store)
    source, sample = human_sample(store, host, "human")
    busy = store.enqueue(source["id"],"voice-match",{"revision":source["revision"]})
    assign_person(store,source["id"],source["revision"],sample["speaker_id"],host["id"])
    assert len(store.tasks(source["id"])) == 1
    assert voices.host_setup(store, FEED)["hosts"][0]["status"] == "initializing"
    assert len(store.tasks(source["id"])) == 1
    store.finish(busy,"succeeded")
    voices.reconcile_host_captures(store)
    assert len(store.tasks(source["id"])) == 2


def test_revoking_and_reenabling_consent_does_not_replay_old_pending_assignment(tmp_path):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    empty_references(store)
    enable_capture(store)
    source, sample = human_sample(store, host, "human")
    busy = store.enqueue(source["id"],"voice-match",{"revision":source["revision"]})
    assign_person(store,source["id"],source["revision"],sample["speaker_id"],host["id"])
    profile = get_show_profile(store, FEED)
    revoked = voices.set_capture_consent(store, FEED, profile["revision"], False)
    voices.set_capture_consent(store, FEED, revoked["revision"], True)
    store.finish(busy,"succeeded")
    voices.reconcile_host_captures(store)
    assert len(store.tasks(source["id"])) == 1


def test_source_epoch_change_invalidates_automatic_capture_without_decoding(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, _ = host_fixture(store)
    allow_reuse(store, host)
    empty_references(store)
    enable_capture(store)
    source, sample = human_sample(store, host, "human")
    current = assign_person(store,source["id"],source["revision"],sample["speaker_id"],host["id"])
    current["source_epoch"] = 1
    with store.connection() as db:
        db.execute("UPDATE jobs SET data=? WHERE id=?", (json.dumps(current),current["id"]))
    monkeypatch.setattr(voices,"analyze",lambda *a,**k: pytest.fail("stale source task decoded audio"))
    task = store.claim()
    with pytest.raises(Conflict,match="permissions"):
        _run_task(store.root,task["id"])
    assert voices.host_setup(store, FEED)["hosts"][0]["references"] == []


@pytest.mark.parametrize("correct_target", [False, True])
def test_real_capture_path_revalidates_human_identity_after_extraction(tmp_path, monkeypatch, correct_target):
    import sys
    from types import SimpleNamespace
    from rss2vid_local import speakers
    store = Store(tmp_path)
    host, guest, current = host_fixture(store, include_guest=True)
    allow_reuse(store, host)
    empty_references(store)
    enable_capture(store)
    current.update(source="source.wav",source_hash="a"*64)
    store.save_pipeline(current)
    (store.job_dir(current["id"])/"source.wav").write_bytes(b"synthetic; never decoded")
    assign_person(store,current["id"],current["revision"],"c"*32,host["id"])
    monkeypatch.setitem(sys.modules,"sherpa_onnx",SimpleNamespace(
        SpeakerEmbeddingExtractorConfig=lambda **k: SimpleNamespace(validate=lambda:True),
        SpeakerEmbeddingExtractor=lambda config: object()))
    monkeypatch.setattr(speakers,"local_models",lambda root:(tmp_path,{}))
    def extract(store, value, identity, extractor, **kwargs):
        assert not kwargs.get("pool_short")  # Enrollment never pools short fragments.
        assign_person(store,value["id"],value["revision"],"c"*32 if correct_target else "d"*32,guest["id"])
        return evidence([1.,0.,0.])
    monkeypatch.setattr(voices,"extract_evidence",extract)
    task = store.claim()
    if correct_target:
        _run_task(store.root,task["id"])
        assert voices.host_setup(store, FEED)["hosts"][0]["references"] == []
    else:
        _run_task(store.root,task["id"])
        assert voices.host_setup(store, FEED)["hosts"][0]["status"] == "ready"
    group = store.get(current["id"])["speakers"][0 if correct_target else 1]
    assert group["person_id"] == guest["id"]
