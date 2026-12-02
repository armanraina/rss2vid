import copy

import pytest

from rss2vid_local import voice_matching as voices
from rss2vid_local.models import Speaker
from rss2vid_local.profiles import add_person, assign_person
from rss2vid_local.store import Store
from test_profiles import FEED, job, picture


def evidence(vector):
    return {"model": voices.MODEL, "seconds": 12, "vectors": [vector, vector]}


@pytest.mark.parametrize("following,overlap,human,expected", [
    ("a",False,False,"person"), ("b",False,False,"review"),
    ("",False,False,"person"), ("a",True,False,"review"), ("a",False,True,"review"),
])
def test_tiny_group_reuses_only_one_clear_confirmed_host_neighbor(following, overlap, human, expected):
    value = {"duration_us":120_000_000,"cues":[],"speakers":[
        Speaker(id=key*32,label=f"Speaker {i+1}",person_id=str(i+1)*32,
                name=f"Host {i+1}",confirmed=True,portrait=key*64+".png",
                portrait_confirmed=True).model_dump() for i,key in enumerate(("a","b"))],
        "speaker_turns":[{"speaker_id":"a"*32,"start_us":0,"end_us":20_000_000},
                         {"speaker_id":"c"*32,"start_us":20_000_000,"end_us":24_000_000}]}
    value["speakers"].append(Speaker(id="c"*32,label="Speaker 3",confirmed=human,
                                      name="Human name" if human else "").model_dump())
    if following:
        value["speaker_turns"].append({"speaker_id":following*32,"start_us":24_000_000,
                                      "end_us":70_000_000})
    if overlap:
        value["speaker_turns"].append({"speaker_id":"b"*32,"start_us":21_000_000,
                                      "end_us":23_000_000})
    refs = [{"person_id":"1"*32,"vectors":[[1.,0.]],"recurring_host":True},
            {"person_id":"2"*32,"vectors":[[0.,1.]],"recurring_host":True}]
    before = copy.deepcopy(value)
    decisions = voices.episode_decisions(value,{},refs)["decisions"]
    if human:
        assert "c"*32 not in decisions and value == before
        return
    decision = decisions["c"*32]
    assert decision["kind"] == expected
    if expected == "person":
        assert decision["person_id"] == "1"*32 and decision["evidence"] == "timeline_continuity"
    assert value == before, "Timing-only reuse must not alter raw voice-reference turns"


def test_episode_decisions_compare_guest_and_hosts_before_excluding_unfamiliar_audio():
    identities = [f"{i+1:032x}" for i in range(6)]
    value = {"duration_us": 1000_000_000, "speakers": [], "speaker_turns": [], "cues": []}
    start = 0
    for i, seconds in enumerate([400, 45, 42, 38, 35, 30]):
        value["speakers"].append(Speaker(id=identities[i], label=f"Speaker {i+1}").model_dump())
        value["speaker_turns"].append({"speaker_id":identities[i], "start_us":start,
                                      "end_us":start+seconds*1_000_000})
        start += seconds*1_000_000
    refs = [{"person_id":"host-a","vectors":[[1.,0.,0.,0.]]},
            {"person_id":"host-b","vectors":[[0.,1.,0.,0.]]}]
    samples = dict(zip(identities, map(evidence, [
        [0.,0.,1.,0.], [.05,.02,.99,.02], [.99,.02,.05,.02],
        [0.,0.,0.,1.], [.707,0.,.707,0.]])))
    result = voices.episode_decisions(value, samples, refs)
    assert result["guest_id"] == identities[0]
    choices = result["decisions"]
    assert choices[identities[1]]["kind"] == "guest"
    assert choices[identities[1]]["target_speaker_id"] == identities[0]
    assert choices[identities[2]]["person_id"] == "host-a"
    assert choices[identities[3]]["kind"] == "other"
    assert choices[identities[4]]["kind"] == "review"
    assert choices[identities[5]]["kind"] == "review"  # Not measured is not a low score.
    value["speakers"][3]["confirmed"] = True
    value["speakers"][3]["name"] = "Human correction"
    assert identities[3] not in voices.episode_decisions(value, samples, refs)["decisions"]
    value["history"] = [{"speakers":[{"id":identities[0],"person_id":"undone-person"}]}]
    corrected = voices.episode_decisions(value,samples,refs)
    assert corrected["guest_id"] != identities[0]
    assert identities[0] not in corrected["decisions"]


def test_short_turn_pooling_uses_disjoint_clean_speech_without_lowering_reference_requirements():
    identity = "a"*32
    value = {"duration_us":30_000_000, "speaker_turns":[
        {"speaker_id":identity,"start_us":i*2_000_000,"end_us":(i*2+1)*1_000_000}
        for i in range(12)]}
    assert voices.voice_windows(value, identity) == []
    windows = voices.pooled_voice_windows(value, identity)
    assert len(windows) == 2
    spans = sorted(span for window in windows for span in window)
    assert all(3_000_000 <= sum(b-a for a,b in window) <= 6_000_000 for window in windows)
    assert all(end <= following for (_,end),(following,_) in zip(spans,spans[1:]))
    assert voices.voice_windows(value, identity) == []  # Enrollment keeps its clean-window gate.


def test_announced_break_never_overrides_clear_or_near_tied_known_voices():
    identities = [f"{i+1:032x}" for i in range(3)]
    value = {"duration_us":300_000_000,"speakers":[
        Speaker(id=key,label=f"Speaker {i}").model_dump() for i,key in enumerate(identities)],
        "speaker_turns":[{"speaker_id":key,"start_us":(20+i*25)*1_000_000,
                          "end_us":(40+i*25)*1_000_000} for i,key in enumerate(identities)],
        "cues":[{"start_us":0,"end_us":10_000_000,"text":"We do need to take an ad break."},
                {"start_us":100_000_000,"end_us":101_000_000,"text":"And we're back."}]}
    refs = [{"person_id":"host-a","vectors":[[1.,0.,0.]]},
            {"person_id":"host-b","vectors":[[0.,1.,0.]]}]
    samples = dict(zip(identities,map(evidence,[[1.,0.,0.],[.707,.707,0.],[0.,0.,1.]])))
    result = voices.episode_decisions(value,samples,refs)["decisions"]
    assert [result[key]["kind"] for key in identities] == ["person","review","other"]
    value["host_reuse"] = {"assignments":{identities[2]:{"kind":"other"}}}
    assert voices.episode_decisions(value,samples,refs)["guest_id"] == ""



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


@pytest.mark.parametrize("scores,winner", [
    ([(.72,.05),(.74,.06)], "host-a"),
    ([(.20,.60),(.15,.58)], "host-b"),
    ([(.25,.45),(.30,.55)], "host-b"),
    ([(.61,.15),(.56,.12)], "host-a"),
])
def test_automatic_host_match_accepts_channel_variation_with_a_clear_margin(scores, winner):
    import math
    refs = [{"person_id":"host-a","vectors":[[1.,0.,0.]]},
            {"person_id":"host-b","vectors":[[0.,1.,0.]]}]
    query = {"model":voices.MODEL,"seconds":12,
             "vectors":[[a,b,math.sqrt(1-a*a-b*b)] for a,b in scores]}
    assert voices.best_match(query, refs, automatic=True)["person_id"] == winner


@pytest.mark.parametrize("scores", [
    [(.52,.40),(.55,.42)],
    [(.40,.10),(.42,.12)],
    [(.90,.05),(.45,.50)],
    [(.75,.05),(.25,.10)],
])
def test_relative_host_match_holds_close_weak_or_inconsistent_windows(scores):
    import math
    refs = [{"person_id":"host-a","vectors":[[1.,0.,0.]]},
            {"person_id":"host-b","vectors":[[0.,1.,0.]]}]
    query = {"model":voices.MODEL,"seconds":12,
             "vectors":[[a,b,math.sqrt(1-a*a-b*b)] for a,b in scores]}
    assert voices.best_match(query, refs, automatic=True) is None


def test_single_reference_does_not_invent_a_margin_against_an_absent_voice():
    assert voices.best_match(evidence([.6,.8,0.]),
        [{"person_id":"only-host","vectors":[[1.,0.,0.]]}], automatic=True) is None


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


def host_fixture(store, *, include_guest=False):
    from rss2vid_local.profiles import get_show_profile
    host = add_person(store, FEED, "A recurring host", picture(), True)
    guest = add_person(store, FEED, "Known guest", picture(), True) if include_guest else None
    voices.set_settings(store, FEED, get_show_profile(store, FEED)["revision"], True, [host["id"]])
    old = mapped(store, "old", host)
    voices.remember_reference(store, old, old["speakers"][0]["id"], evidence([1.,0.,0.]), consent=True)
    if guest:
        old_guest = mapped(store, "old-guest", guest)
        voices.remember_reference(store, old_guest, old_guest["speakers"][0]["id"],
                                  evidence([0.,1.,0.]), consent=True)
    new = job(store, "current")
    new.update(duration_us=120_000_000, speakers=[
        Speaker(id="c"*32, label="Speaker 1").model_dump(),
        Speaker(id="d"*32, label="Speaker 2").model_dump()],
        speaker_turns=[{"id":"e"*32, "speaker_id":"c"*32, "start_us":0, "end_us":60_000_000, "confirmed":False},
                       {"id":"f"*32, "speaker_id":"d"*32, "start_us":60_000_000, "end_us":120_000_000,
                        "confirmed":False}])
    store.save_pipeline(new)
    return host, guest, new


def allow_reuse(store, host):
    from rss2vid_local.profiles import get_show_profile
    return voices.set_host_settings(store, FEED, get_show_profile(store, FEED)["revision"], True,
                                    recurring_hosts=[host["id"]])


def synthetic_analysis(monkeypatch, vectors, calls):
    def analyze(store, current, progress, **kwargs):
        calls.append(kwargs)
        for identity in kwargs.get("group_ids", vectors):
            if identity in vectors:
                voices.cache_evidence(store, current, identity, evidence(vectors[identity]))
    monkeypatch.setattr(voices, "analyze", analyze)


def test_legacy_opt_in_never_enables_reuse_and_disabled_settings_never_scan(tmp_path, monkeypatch):
    from rss2vid_local.profiles import get_show_profile
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[1.,0.,0.]}, calls)
    assert not voices.describe(store, current)["auto_reuse_hosts_enabled"]
    voices.reuse_hosts(store, current, lambda *args: None)
    assert calls == []
    allow_reuse(store, host)
    voices.set_settings(store, FEED, get_show_profile(store, FEED)["revision"], False, [host["id"]])
    voices.reuse_hosts(store, store.get(current["id"]), lambda *args: None)
    assert calls == []
    assert not get_show_profile(store, FEED)["auto_reuse_hosts_enabled"]
    assert voices.describe(store, current)["references"]


def test_hosts_only_multiple_fragments_reuse_with_provenance_and_undo_sticks(tmp_path, monkeypatch):
    from rss2vid_local.profiles import replace_assignment
    from rss2vid_local.readiness import speaker_readiness
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[1.,.02,0.], "d"*32:[.99,.01,0.]}, calls)
    assigned = voices.reuse_hosts(store, current, lambda *args: None)
    assert {g["person_id"] for g in assigned["speakers"]} == {host["id"]}
    assert speaker_readiness(assigned)["ready"]
    assert len(assigned["visual"]["featured"]) == 1
    state = voices.describe(store, assigned)
    assert len(state["mapped_groups"]) == 2
    assert all(g["reason"] and g["reference_ids"] and g["method"] == "authorized_local_recurring_host"
               for g in state["mapped_groups"])
    undone = replace_assignment(store, current["id"], assigned["revision"], "c"*32, undo=True)
    assert not undone["speakers"][0]["person_id"]
    reopened = voices.reuse_hosts(store, undone, lambda *args: None)
    assert len(calls) == 1 and not reopened["speakers"][0]["person_id"]
    assert len(voices.describe(store, reopened)["mapped_groups"]) == 1


def test_tiny_fragment_follows_a_host_matched_this_pass_but_never_becomes_a_reference(tmp_path, monkeypatch):
    from rss2vid_local.profiles import replace_assignment
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    current["speaker_turns"] = [
        {"id":"1"*32,"speaker_id":"c"*32,"start_us":0,"end_us":20_000_000,"confirmed":False},
        {"id":"2"*32,"speaker_id":"d"*32,"start_us":20_000_000,"end_us":24_000_000,"confirmed":False},
        {"id":"3"*32,"speaker_id":"c"*32,"start_us":24_000_000,"end_us":120_000_000,"confirmed":False}]
    store.save_pipeline(current)
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[1.,0.,0.]}, calls)
    assigned = voices.reuse_hosts(store, current, lambda *args:None)
    assert assigned["speakers"][1]["person_id"] == host["id"]
    assert assigned["host_reuse"]["assignments"]["d"*32]["evidence"] == "timeline_continuity"
    assert assigned["speaker_turns"] == current["speaker_turns"]
    with pytest.raises(ValueError,match="not an inferred host assignment"):
        voices.remember_reference(store,assigned,"d"*32,evidence([1.,0.,0.]),consent=True)
    undone = replace_assignment(store,current["id"],assigned["revision"],"d"*32,undo=True)
    assert not voices.reuse_hosts(store,undone,lambda *args:None)["speakers"][1]["person_id"]
    assert len(voices.describe(store,store.get(current["id"]))["references"]) == 1


def test_tiny_fragment_is_reconsidered_once_when_a_neighbor_becomes_a_confirmed_host():
    value = {"source_hash":"source","duration_us":80_000_000,"cues":[],
        "speakers":[Speaker(id=key*32,label=f"Speaker {i+1}").model_dump()
                    for i,key in enumerate(("a","b"))],
        "speaker_turns":[{"speaker_id":"a"*32,"start_us":0,"end_us":20_000_000},
                         {"speaker_id":"b"*32,"start_us":20_000_000,"end_us":24_000_000},
                         {"speaker_id":"a"*32,"start_us":24_000_000,"end_us":80_000_000}]}
    usable = [{"reference_id":"reference","reference_digest":"digest",
               "recurring_host":True,"person_id":"1"*32}]
    old_key = next(key for identity,key,_ in voices._comparison_plan(value,usable,[]) if identity=="b"*32)
    value["host_reuse"] = {"attempted":{"b"*32:old_key},"policies":{"b"*32:voices.AUTO_POLICY}}
    value["speakers"][0].update(person_id="1"*32,name="Host",confirmed=True,portrait_confirmed=True)
    changed = voices._comparison_plan(value,usable,[])
    assert len(changed) == 1 and changed[0][0] == "b"*32 and changed[0][1] != old_key
    value["host_reuse"]["attempted"]["b"*32] = changed[0][1]
    assert voices._comparison_plan(value,usable,[]) == [], "Unchanged abstentions must not loop"


@pytest.mark.parametrize("second", [[0.,1.,0.], [0.,0.,1.], [.71,.70,0.], [.40,.35,.85]])
def test_known_guest_unknown_noisy_and_ambiguous_voices_remain_unresolved(tmp_path, monkeypatch, second):
    from rss2vid_local.readiness import speaker_readiness
    store = Store(tmp_path)
    host, guest, current = host_fixture(store, include_guest=True)
    allow_reuse(store, host)
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[1.,.01,0.], "d"*32:second}, calls)
    assigned = voices.reuse_hosts(store, current, lambda *args: None)
    assert assigned["speakers"][0]["person_id"] == host["id"]
    assert not assigned["speakers"][1]["person_id"]
    assert not speaker_readiness(assigned)["ready"]
    if second == [0.,1.,0.]:
        assert voices.describe(store, assigned)["suggestions"] == []


def test_absent_host_never_assigned_and_removal_revokes_authorization(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, guest, current = host_fixture(store, include_guest=True)
    allow_reuse(store, host)
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[0.,1.,0.], "d"*32:[0.,0.,1.]}, calls)
    result = voices.reuse_hosts(store, current, lambda *args: None)
    assert not any(g["person_id"] for g in result["speakers"])
    reference = next(r for r in voices.describe(store, result)["references"] if r["person_id"] == host["id"])
    voices.forget_reference(store, FEED, reference["id"])
    other = job(store, "after-reference-removal")
    other["speakers"] = [Speaker(id="a"*32, label="Speaker 1").model_dump()]
    store.save_pipeline(other)
    voices.reuse_hosts(store, other, lambda *args: None)
    assert len(calls) == 1


def test_one_of_two_hosts_absent_is_not_filled_by_frequency_or_group_number(tmp_path, monkeypatch):
    from rss2vid_local.profiles import get_show_profile
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    absent = add_person(store, FEED, "Another recurring host", picture(), True)
    previous = mapped(store, "previous-other-host", absent)
    voices.remember_reference(store, previous, previous["speakers"][0]["id"],
                              evidence([0.,1.,0.]), consent=True)
    voices.set_host_settings(store, FEED, get_show_profile(store, FEED)["revision"], True,
                             recurring_hosts=[host["id"], absent["id"]])
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[1.,0.,0.], "d"*32:[0.,0.,1.]}, calls)
    assigned = voices.reuse_hosts(store, current, lambda *args: None)
    assert assigned["speakers"][0]["person_id"] == host["id"]
    assert not assigned["speakers"][1]["person_id"]
    assert absent["id"] not in {g["person_id"] for g in assigned["speakers"]}


def test_explicit_correction_is_not_overwritten_on_next_preparation(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, guest, current = host_fixture(store, include_guest=True)
    allow_reuse(store, host)
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[1.,0.,0.]}, calls)
    assigned = voices.reuse_hosts(store, current, lambda *args: None)
    corrected = assign_person(store, assigned["id"], assigned["revision"], "c"*32, guest["id"])
    voices.reuse_hosts(store, corrected, lambda *args: None)
    assert store.get(current["id"])["speakers"][0]["person_id"] == guest["id"]
    assert not voices.describe(store, store.get(current["id"]))["mapped_groups"]
    assert len(calls) == 1


def test_reference_revocation_during_comparison_prevents_automatic_confirmation(tmp_path, monkeypatch):
    from rss2vid_local.store import Conflict
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    from rss2vid_local import profiles
    copy_asset = profiles._copy_asset
    reference = voices.describe(store, current)["references"][0]["id"]
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[1.,0.,0.]}, calls)

    def revoke_during_copy(*args):
        copy_asset(*args)
        voices.forget_reference(store, FEED, reference)

    monkeypatch.setattr(profiles, "_copy_asset", revoke_during_copy)
    with pytest.raises(Conflict, match="references changed"):
        voices.reuse_hosts(store, current, lambda *args: None)
    assert not any(g["person_id"] for g in store.get(current["id"])["speakers"])


def test_settings_route_is_revision_checked_per_show_and_get_never_analyzes(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from rss2vid_local.host_routes import hosts_router
    from rss2vid_local.profiles import get_show_profile
    from rss2vid_local.store import Conflict
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    app = FastAPI()
    app.include_router(hosts_router(store))
    monkeypatch.setattr(voices, "analyze", lambda *args, **kwargs: pytest.fail("GET must never analyze"))
    before = copy.deepcopy(store.get(current["id"]))
    with TestClient(app) as client:
        response = client.get("/api/shows/hosts", params={"feed":FEED})
        assert response.status_code == 200 and not response.json()["auto_reuse_hosts_enabled"]
        profile = response.json()
        response = client.post("/api/shows/hosts", json={"feed":FEED, "revision":profile["revision"],
                                                       "auto_reuse_hosts_enabled":True})
        assert response.status_code == 200
        assert response.json()["people"] == profile["people"]
        assert response.json()["rights_confirmed"] == profile["rights_confirmed"]
        assert response.json()["auto_reuse_hosts_enabled"]
        assert not get_show_profile(store, "https://example.org/other").get("auto_reuse_hosts_enabled", False)
        assert voices.describe(store, current)["references"]
        assert store.get(current["id"]) == before
    with pytest.raises(Conflict):
        voices.set_host_settings(store, FEED, profile["revision"], False)
    updated = voices.set_host_settings(store, FEED, get_show_profile(store, FEED)["revision"], False)
    assert not updated["auto_reuse_hosts_enabled"]
    assert voices.describe(store, current)["references"]


def test_explicit_suggestion_analysis_and_ordinary_reads_never_assign(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    calls = []
    synthetic_analysis(monkeypatch, {"c"*32:[1.,0.,0.]}, calls)
    voices.analyze(store, current, lambda *args: None)
    assert voices.describe(store, current)["suggestions"]
    assert not any(g["person_id"] for g in store.get(current["id"])["speakers"])
    assert "host_reuse" not in store.get(current["id"])
