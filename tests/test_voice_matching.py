import copy

import pytest

from rss2vid_local import voice_matching as voices
from rss2vid_local.models import Speaker
from rss2vid_local.profiles import add_person, assign_person
from rss2vid_local.store import Store
from test_profiles import FEED, job, picture


def evidence(vector):
    return {"model": voices.MODEL, "seconds": 12, "vectors": [vector, vector]}


def mapped(store, guid, person):
    value = job(store, guid)
    value["speakers"] = [Speaker(id=("a" if guid == "old" else "b")*32, label="Speaker 1").model_dump()]
    store.save_pipeline(value)
    return assign_person(store, value["id"], 0, value["speakers"][0]["id"], person["id"])


def test_audio_suggestions_abstain_for_absent_new_ambiguous_and_mixed_voices():
    refs = [{"person_id":"host-a","vectors":[[1.,0.,0.]]},
            {"person_id":"host-b","vectors":[[0.,1.,0.]]}]
    assert voices.best_match(evidence([.99,.04,.05]), refs)["person_id"] == "host-a"
    assert voices.best_match(evidence([0.,0.,1.]), refs) is None
    assert voices.best_match(evidence([.71,.70,0.]), refs) is None
    assert voices.best_match(evidence([0.,1.,0.]), refs[:1]) is None
    assert voices.best_match({"vectors":[[1.,0.,0.],[0.,1.,0.]],"model":voices.MODEL,"seconds":12}, refs) is None


def test_only_opted_in_confirmed_same_show_references_can_suggest_changed_group_ids(tmp_path):
    store = Store(tmp_path)
    person = add_person(store, FEED, "Arman", picture(), True)
    old = mapped(store, "old", person)
    with pytest.raises(ValueError, match="permission|consent"):
        voices.remember_reference(store, old, old["speakers"][0]["id"], evidence([1.,0.,0.]), consent=False)
    voices.set_settings(store, FEED, 1, True, [person["id"]])
    voices.remember_reference(store, old, old["speakers"][0]["id"], evidence([1.,0.,0.]), consent=True)
    new = job(store, "new")
    new["speakers"] = [Speaker(id="f"*32, label="Speaker 7").model_dump()]
    store.save_pipeline(new)
    voices.cache_evidence(store, new, "f"*32, evidence([.98,.05,.01]))
    before = copy.deepcopy(store.get(new["id"]))
    state = voices.describe(store, new)
    assert state["suggestions"][0]["person_id"] == person["id"]
    assert state["suggestions"][0]["speaker_id"] == "f"*32
    assert state["references"][0]["speaker_label"] == "Speaker 1"
    assert "vectors" not in str(state) and "vector" not in str(state)
    assert store.get(new["id"]) == before
    assert not new.get("visual", {}).get("featured")
    other = {**new, "episode":{**new["episode"],"feed":"https://example.org/other"}}
    assert voices.describe(store, other)["suggestions"] == []
    voices.set_settings(store, FEED, 2, False, [person["id"]])
    assert voices.describe(store, new)["suggestions"] == []
    voices.forget_reference(store, FEED, state["references"][0]["id"])
    assert voices.describe(store, new)["references"] == []


def test_reference_reassignment_and_query_turn_edits_revoke_stale_evidence(tmp_path):
    store = Store(tmp_path)
    person = add_person(store, FEED, "Host", picture(), True)
    other = add_person(store, FEED, "Guest", picture(), True)
    voices.set_settings(store, FEED, 2, True, [person["id"]])
    old = mapped(store, "old", person)
    voices.remember_reference(store, old, old["speakers"][0]["id"], evidence([1.,0.,0.]), consent=True)
    new = job(store, "new")
    new["speakers"] = [Speaker(id="f"*32, label="Speaker 2").model_dump()]
    store.save_pipeline(new)
    voices.cache_evidence(store, new, "f"*32, evidence([1.,0.,0.]))
    assert voices.describe(store, new)["suggestions"]
    changed = {**new,"speaker_turns":[{"speaker_id":"f"*32,"start_us":1,"end_us":3}]}
    assert voices.describe(store, changed)["suggestions"] == []
    assign_person(store, old["id"], old["revision"], old["speakers"][0]["id"], other["id"])
    assert voices.describe(store, new)["suggestions"] == []


def test_voice_windows_exclude_overlaps_and_do_not_repeat_short_samples():
    value = {"speakers": [],"speaker_turns":[
        {"speaker_id":"a","start_us":0,"end_us":30_000_000},
        {"speaker_id":"b","start_us":10_000_000,"end_us":20_000_000}]}
    windows = voices.voice_windows(value, "a")
    assert 8 <= sum((b-a)/1e6 for a,b in windows) <= 18
    assert len(windows) >= 2
    assert all(b <= 10_000_000 or a >= 20_000_000 for a,b in windows)
    assert voices.voice_windows({"speaker_turns":[{"speaker_id":"a","start_us":0,"end_us":3_000_000}]},"a") == []
    assert voices.voice_windows({"duration_us":6_000_000,"speaker_turns":[
        {"speaker_id":"a","start_us":0,"end_us":6_000_000}]},"a") == [(0,3_000_000),(3_000_000,6_000_000)]


def test_reference_api_requires_opt_in_and_explicit_permission_and_never_queues_upload(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from rss2vid_local.api import create_app
    from rss2vid_local.worker import _run_task
    store = Store(tmp_path)
    person = add_person(store,FEED,"Host",picture(),True)
    value = mapped(store,"old",person)
    url = f"/api/jobs/{value['id']}"
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        body = {"revision":value["revision"],"speaker_id":value["speakers"][0]["id"]}
        assert client.post(url+"/voices/analyze",json={**body,"consent":True}).status_code == 400
        response = client.post(url+"/voice-settings",json={
            "revision":1,"enabled":True,"recurring_hosts":[person["id"]]})
        assert response.status_code == 200,response.text
        assert client.post(url+"/voices/analyze",json=body).status_code == 400
        response = client.post(url+"/voices/analyze",json={**body,"consent":True})
        assert response.status_code == 200,response.text
        assert client.delete(url+"/voice-cache").status_code == 409
        def analyze(store,job,progress,*,speaker_id,consent):
            voices.remember_reference(store,job,speaker_id,evidence([1.,0.,0.]),consent=consent)
        monkeypatch.setattr(voices,"analyze",analyze)
        task = store.claim()
        assert task["kind"] == "voice-reference"
        _run_task(store.root,task["id"])
        state = client.get(url).json()["voice_matching"]
        assert len(state["references"]) == 1
        assert all(t["kind"] not in ("youtube-upload","batch_private") for t in store.tasks(value["id"]))
        assert client.delete(url+"/voice-references/"+state["references"][0]["id"]).status_code == 200
        assert client.get(url).json()["voice_matching"]["references"] == []


def test_removing_person_during_capture_cannot_recreate_reference(tmp_path,monkeypatch):
    from rss2vid_local.profiles import get_show_profile, remove_person
    from rss2vid_local.store import Conflict
    store = Store(tmp_path)
    person = add_person(store,FEED,"Host",picture(),True)
    old = mapped(store,"old",person)
    voices.set_settings(store,FEED,1,True,[])
    cache = voices.cache_evidence
    def remove_during_save(*args):
        cache(*args)
        remove_person(store,FEED,get_show_profile(store,FEED)["revision"],person["id"])
    monkeypatch.setattr(voices,"cache_evidence",remove_during_save)
    with pytest.raises(Conflict,match="permissions"):
        voices.remember_reference(store,old,old["speakers"][0]["id"],evidence([1.,0.,0.]),consent=True)
    assert voices.describe(store,old)["references"] == []
