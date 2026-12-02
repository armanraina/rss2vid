import copy

from rss2vid_local.models import Speaker, SpeakerTurn, Cue
from rss2vid_local.readiness import speaker_readiness, unclustered_spans
from rss2vid_local.voice_matching import MODEL, fingerprint, voice_windows

A, B = "a"*32, "b"*32


def recording():
    return {"id":"c"*32,"source_hash":"source","duration_us":120_000_000,"history":[],
        "speakers":[Speaker(id=key,label=f"Speaker {i+1}",name=f"Host {i+1}",confirmed=True,
                    person_id=str(i+1)*32,portrait=f"{str(i+1)*64}.png",portrait_confirmed=True).model_dump()
                    for i,key in enumerate((A,B))],
        "speaker_turns":[SpeakerTurn(start_us=0,end_us=10_000_000,speaker_id=A).model_dump(),
                         SpeakerTurn(start_us=12_000_000,end_us=30_000_000,speaker_id=B).model_dump()],
        "cues":[Cue(start_us=9_000_000,end_us=11_000_000,text="Before").model_dump(),
                Cue(start_us=11_000_000,end_us=13_000_000,text="After").model_dump()]}


def project(job, plan):
    result = copy.deepcopy(job)
    result["speakers"].extend(plan["groups"])
    result["voice_passages"] = {key:value for key,value in plan.items() if key!="groups"}
    return result


def test_speaker_change_splits_at_caption_boundary_without_changing_original_timing_or_reference_audio():
    from rss2vid_local.voice_passages import plan, effective_turns
    job = recording()
    before = copy.deepcopy(job)
    value = plan(job,[],{},query=lambda spans:None)
    result = project(job,value)
    assert len(value["items"]) == 1
    assert [(p["speaker_id"],p["start_us"],p["end_us"]) for p in value["items"][0]["parts"]] == [
        (A,10_000_000,11_000_000),(B,11_000_000,12_000_000)]
    assert not unclustered_spans(result)
    assert speaker_readiness(result)["ready"]
    assert fingerprint(job,A) == fingerprint(result,A)
    assert voice_windows(job,A) == voice_windows(result,A)
    assert job == before
    assert sorted((t["start_us"],t["end_us"]) for t in effective_turns(result)) == [
        (0,10_000_000),(10_000_000,11_000_000),(11_000_000,12_000_000),(12_000_000,30_000_000)]


def test_same_person_fragments_absorb_a_gap_and_tiny_one_sided_speech_never_needs_review():
    from rss2vid_local.voice_passages import plan
    job = recording()
    job["speakers"][1].update(person_id=job["speakers"][0]["person_id"])
    value = plan(job,[],{},query=lambda spans:None)
    assert len({part["speaker_id"] for part in value["items"][0]["parts"]}) == 1
    job["speaker_turns"] = job["speaker_turns"][:1]
    job["cues"] = [Cue(start_us=10_000_000,end_us=12_000_000,text="A short tail").model_dump()]
    value = plan(job,[],{},query=lambda spans:None)
    assert value["items"][0]["kind"] == "nearest"
    assert value["items"][0]["parts"][0]["speaker_id"] == A
    assert not value["groups"]


def test_too_short_without_a_clear_neighbor_is_other_audio_not_review():
    from rss2vid_local.voice_passages import plan
    job = recording()
    job["cues"] = [Cue(start_us=90_000_000,end_us=91_000_000,text="Tiny speech").model_dump()]
    value = plan(job,[],{},query=lambda spans:None)
    assert value["items"][0]["kind"] == "other"
    assert value["groups"][0]["not_main"]
    assert speaker_readiness(project(job,value))["ready"]


def test_only_genuine_multi_second_acoustic_ties_create_one_ordinary_review_group():
    from rss2vid_local.voice_passages import plan
    job = recording()
    job["cues"] = [Cue(start_us=50_000_000,end_us=58_000_000,text="Ambiguous speech").model_dump(),
                   Cue(start_us=80_000_000,end_us=88_000_000,text="More ambiguous speech").model_dump()]
    refs = [{"person_id":job["speakers"][0]["person_id"],"vectors":[[1.,0.,0.]]},
            {"person_id":job["speakers"][1]["person_id"],"vectors":[[0.,1.,0.]]}]
    evidence = {"model":MODEL,"seconds":8,"vectors":[[.707,.707,0.],[.707,.707,0.]]}
    value = plan(job,refs,{},query=lambda spans:evidence)
    assert len(value["groups"]) == 1
    assert value["groups"][0]["review_required"]
    assert [item["kind"] for item in value["items"]] == ["review","review"]
    unresolved = speaker_readiness(project(job,value))["unresolved"]
    assert len(unresolved) == 1 and unresolved[0]["speaker_id"]


def test_acoustic_winner_is_reused_and_low_similarity_is_other_audio():
    from rss2vid_local.voice_passages import plan
    job = recording()
    job["cues"] = [Cue(start_us=50_000_000,end_us=58_000_000,text="Speech").model_dump()]
    refs = [{"person_id":job["speakers"][0]["person_id"],"vectors":[[1.,0.,0.]]},
            {"person_id":job["speakers"][1]["person_id"],"vectors":[[0.,1.,0.]]}]
    def evidence(vector):
        return {"model":MODEL,"seconds":8,"vectors":[vector,vector]}
    good = plan(job,refs,{},query=lambda spans:evidence([1.,0.,0.]))
    assert good["items"][0]["parts"][0]["speaker_id"] == A
    low = plan(job,refs,{},query=lambda spans:evidence([0.,0.,1.]))
    assert low["items"][0]["kind"] == "other"


def test_context_changes_invalidate_automatic_coverage_and_never_hide_new_manual_timing():
    from rss2vid_local.voice_passages import plan
    job = recording()
    result = project(job,plan(job,[],{},query=lambda spans:None))
    result["speaker_turns"][0]["end_us"] -= 500_000
    assert unclustered_spans(result)
    result["voice_passages"]["items"][0]["parts"][0]["speaker_id"] = "f"*32
    assert unclustered_spans(result)


def test_automatic_decision_can_be_reviewed_and_human_choice_survives_repeat_preparation():
    from rss2vid_local.voice_passages import plan, review, pending
    job = recording()
    result = project(job,plan(job,[],{},query=lambda spans:None))
    result.update(review(result,result["voice_passages"]["items"][0]["id"]))
    assert not speaker_readiness(result)["ready"]
    assert len(speaker_readiness(result)["unresolved"]) == 1
    assert not pending(result)
    repeat = plan(result,[],{},query=lambda spans:None)
    assert repeat["items"] == result["voice_passages"]["items"]


def test_merging_a_voice_preserves_other_projected_decisions():
    from rss2vid_local.voice_passages import plan
    from rss2vid_local.speakers import merge_groups
    job = recording()
    result = project(job,plan(job,[],{},query=lambda spans:None))
    result.update(merge_groups(result,B,A))
    assert not unclustered_spans(result)


def test_transition_graphic_follows_effective_turns_even_when_one_caption_straddles_two_voices():
    from rss2vid_local.voice_passages import plan
    from rss2vid_local.speakers import assign_cues
    from rss2vid_local.visuals import scene
    job = recording()
    job["visual"]={"preset":"studio_ring","featured":[A,B]}
    job["cues"]=[Cue(start_us=9_000_000,end_us=13_000_000,text="Two voices").model_dump()]
    result=project(job,plan(job,[],{},query=lambda spans:None))
    from rss2vid_local.voice_passages import effective_turns
    result["cues"]=assign_cues(result["cues"],effective_turns(result))
    value=scene(result,10_000_000,12_000_000)
    assert [(part["start_us"],part["end_us"],part["active"]) for part in value["activity"]] == [
        (0,1_000_000,[0]),(1_000_000,2_000_000,[1])]


def test_new_human_identification_reconsiders_defaults_but_not_manual_review_choices():
    from rss2vid_local.voice_passages import plan, pending, review
    job=recording()
    for group in job["speakers"]:
        group.update(person_id="",confirmed=False,portrait="",portrait_confirmed=False,name="")
    result=project(job,plan(job,[],{},query=lambda spans:None))
    assert result["voice_passages"]["items"][0]["kind"] == "other"
    manual=copy.deepcopy(result)
    manual.update(review(manual,manual["voice_passages"]["items"][0]["id"]))
    for value in (result,manual):
        value["speakers"][0].update(recording()["speakers"][0])
    assert pending(result)
    assert not pending(manual)
    corrected=plan(result,[],{},query=lambda spans:None)
    assert corrected["items"][0]["parts"][0]["speaker_id"] == A
    held=plan(manual,[],{},query=lambda spans:None)
    assert held["items"] == manual["voice_passages"]["items"]


def test_stale_derived_caption_labels_cannot_hide_new_timing_gaps():
    from rss2vid_local.voice_passages import plan, effective_turns, pending
    from rss2vid_local.speakers import assign_cues, resolve_speakers
    job=recording()
    result=project(job,plan(job,[],{},query=lambda spans:None))
    result["cues"]=assign_cues(result["cues"],effective_turns(result))
    resolve_speakers(result)
    result["speaker_turns"][0]["end_us"]=9_000_000
    assert unclustered_spans(result) == [(9_000_000,12_000_000)]
    assert pending(result)
    from rss2vid_local.pipeline import snapshot
    result.update(title="Synthetic",brand={"show":"Synthetic","accent":"#83e6c2","logo":""},clips=[],episode={})
    assert all(not cue["confirmed"] and not cue["speaker"] for cue in snapshot(result,"episode",False)["cues"])


def test_worker_catches_up_gap_only_jobs_once_and_api_review_is_revision_guarded(tmp_path, monkeypatch):
    import pytest
    from fastapi.testclient import TestClient
    from test_host_followup import scenario
    from rss2vid_local.profiles import assign_person
    from rss2vid_local.api import create_app
    from rss2vid_local.host_followup import reconcile
    from rss2vid_local.worker import _run_task
    from rss2vid_local import voice_matching as voices
    store, hosts, job = scenario(tmp_path)
    for group, person in zip(job["speakers"][:2],hosts):
        job = assign_person(store,job["id"],job["revision"],group["id"],person["id"])
    job["speakers"][2]["not_main"] = True
    second = job["speaker_turns"][1]
    second["end_us"] = 98_000_000
    job["cues"][1].update(speaker_id="",speaker="",confirmed=False)
    job["speaker_turns"].append(dict(second,id="9"*32,start_us=100_000_000,end_us=160_000_000))
    job["speaker_turns"].sort(key=lambda turn:turn["start_us"])
    store.save_pipeline(job)
    before = copy.deepcopy(job)
    monkeypatch.setattr(voices,"analyze",lambda *a,**k:pytest.fail("No voice group requires a new sample"))
    queued = reconcile(store)
    assert len(queued) == 1
    task = store.claim()
    _run_task(store.root,task["id"])
    assert store.tasks(job["id"])[0]["status"] == "succeeded"
    result = store.get(job["id"])
    assert result["revision"] == before["revision"]+1
    assert result["speaker_turns"] == before["speaker_turns"]
    assert result["speakers"] == before["speakers"]
    assert not unclustered_spans(result)
    assert reconcile(store) == []
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as client:
        url=f"/api/library/jobs/{job['id']}/voice-decisions/review"
        body={"revision":before["revision"],"decision_id":result["voice_passages"]["items"][0]["id"]}
        assert client.post(url,json=body,headers={"Origin":"http://127.0.0.1:8765"}).status_code == 409
        body["revision"] = result["revision"]
        response = client.post(url,json=body,headers={"Origin":"http://127.0.0.1:8765"})
        assert response.status_code == 200,response.text
        assert response.json()["speaker_readiness"]["unresolved"][0]["speaker_id"]
        value=response.json()
        excluded=client.post(f"/api/library/jobs/{job['id']}/speakers/exclude",
            json={"revision":value["revision"],"speaker_id":value["speaker_readiness"]["unresolved"][0]["speaker_id"]},
            headers={"Origin":"http://127.0.0.1:8765"})
        assert excluded.status_code == 200,excluded.text
        assert excluded.json()["speaker_readiness"]["ready"]
    assert reconcile(store) == []


def test_excluding_likely_guest_excludes_aliases_and_promotes_next_largest_unresolved_voice():
    from rss2vid_local.speakers import exclude_group, resolve_speakers
    from rss2vid_local.readiness import likely_guest
    job=recording()
    for group in job["speakers"]:
        group.update(name="",confirmed=False,portrait="",portrait_confirmed=False,person_id="")
    alias=Speaker(id="d"*32,label="Speaker 3",same_voice_as=B).model_dump()
    job["speakers"].append(alias)
    job["speaker_turns"].append(SpeakerTurn(start_us=40_000_000,end_us=44_000_000,speaker_id=alias["id"]).model_dump())
    job["host_reuse"]={"guest_id":B}
    assert likely_guest(job)==B
    job.update(exclude_group(job,B))
    resolve_speakers(job)
    assert all(g["not_main"] for g in job["speakers"] if g["id"] in (B,alias["id"]))
    assert not any(g.get("same_voice_as") for g in job["speakers"])
    assert likely_guest(job)==A
    assert job["host_reuse"]["guest_id"]==A
