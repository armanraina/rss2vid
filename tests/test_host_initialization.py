import copy

import pytest
from fastapi.testclient import TestClient

from rss2vid_local import host_initialization as learning, voice_matching as voices
from rss2vid_local.api import create_app
from rss2vid_local.models import Cue, Speaker, file_hash
from rss2vid_local.profiles import add_person, get_show_profile
from rss2vid_local.store import Conflict, Store
from rss2vid_local.worker import _run_task
from test_host_capture import empty_references
from test_host_setup import human_sample
from test_profiles import FEED, job, picture
from test_voice_matching import allow_reuse, evidence, host_fixture


def fixture(store, count=3):
    host, _, current = host_fixture(store)
    allow_reuse(store, host)
    empty_references(store)
    choices = [human_sample(store, host, f"source-{i}")[0] for i in range(count)]
    profile = get_show_profile(store, FEED)
    voices.set_capture_consent(store, FEED, profile["revision"], True)
    return host, current, choices


def synthetic(monkeypatch, calls, *, failures=None, no_op=()):
    failures = failures or {}
    def analyze(store, value, progress, **kwargs):
        if kwargs.get("speaker_id"):
            calls.append(value["id"])
            if value["id"] in failures:
                raise failures[value["id"]]
            if value["id"] in no_op:
                return
            voices.remember_reference(store, value, kwargs["speaker_id"], evidence([1.,0.,0.]),
                                      consent=True,profile_revision=kwargs["profile_revision"])
        else:
            for identity in kwargs["group_ids"]:
                voices.cache_evidence(store, value, identity,
                                      evidence([1.,0.,0.] if identity=="c"*32 else [0.,0.,1.]))
    monkeypatch.setattr(voices,"analyze",analyze)


def test_automatic_selection_falls_back_on_poor_and_stale_speech_once_then_reuses_after_reload(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, current, choices = fixture(store)
    calls = []
    synthetic(monkeypatch,calls,failures={choices[-1]["id"]:voices.InsufficientVoice("noisy"),
                                        choices[-2]["id"]:Conflict("sample changed")})
    assigned = voices.reuse_hosts(store,current,lambda *a:None)
    assert calls == [j["id"] for j in reversed(choices)]
    group = assigned["speakers"][0]
    assert group["person_id"]==host["id"] and group["name"]==host["name"]
    assert group["confirmed"] and group["portrait_confirmed"] and group["portrait"]==host["portrait"]
    assert not assigned["speakers"][1]["person_id"]  # Unknown guest.
    provenance = voices.describe(store,assigned)["mapped_groups"][0]
    assert provenance["similarity"] >= voices.AUTO_SCORE and provenance["margin"] >= voices.AUTO_MARGIN
    assert provenance["reason"] and provenance["reference_ids"]
    after = Store(tmp_path)
    for guid in ("second", "third"):
        following = job(after,guid)
        following.update(speakers=copy.deepcopy(current["speakers"]),speaker_turns=current["speaker_turns"],
                         duration_us=current["duration_us"])
        after.save_pipeline(following)
        reused = voices.reuse_hosts(after,following,lambda *a:None)
        assert reused["speakers"][0]["person_id"]==host["id"]
    assert len(calls)==3
    assert get_show_profile(after,FEED)["host_fingerprint_consent"]


def test_no_op_capture_is_not_reported_ready_and_fallback_is_bounded(tmp_path, monkeypatch):
    store = Store(tmp_path)
    host, current, choices = fixture(store,5)
    calls = []
    synthetic(monkeypatch,calls,no_op={j["id"] for j in choices})
    learning.initialize(store,FEED,lambda *a:None)
    assert len(calls)==learning.MAX_CANDIDATES
    status=voices.host_setup(store,FEED)["hosts"][0]
    assert status["initialization"]["status"]=="waiting"
    assert status["initialization"]["reason"]=="Waiting for confirmed speech"
    assert status["usable_reference_count"]==0 and status["candidate_count"]==5
    assert not status["learning_available"]
    assert status["consent_required"] is False
    for _ in range(3):
        learning.initialize(Store(tmp_path),FEED,lambda *a:None)
        voices.host_setup(store,FEED)
    assert len(calls)==3
    with pytest.raises(ValueError,match="Waiting for confirmed"):
        voices.queue_host_comparison(store,current["id"],current["revision"])
    human_sample(store,host,"new-confirmed-speech")
    assert voices.host_setup(store,FEED)["hosts"][0]["learning_available"]
    learning.initialize(store,FEED,lambda *a:None)
    assert len(calls)==4 and voices.host_setup(store,FEED)["setup_complete"]


def test_existing_queued_capture_is_deduplicated_and_never_duplicated_by_prepare(tmp_path, monkeypatch):
    store=Store(tmp_path)
    host,current,choices=fixture(store)
    profile=get_show_profile(store,FEED)
    selected=voices.host_setup(store,FEED)["hosts"][0]["candidates"][0]
    result=voices.queue_host_setup(store,FEED,profile["revision"],
        [{k:selected[k] for k in ("person_id","job_id","speaker_id","revision")}],consent=True)
    monkeypatch.setattr(voices,"analyze",lambda *a,**k:pytest.fail("existing capture duplicated"))
    returned=learning.set_recognition(store,FEED,profile["revision"],True)
    assert returned["task_ids"]==result["task_ids"]
    assert voices.reuse_hosts(store,current,lambda *a:None)==current
    assert voices.host_setup(store,FEED)["hosts"][0]["status"]=="initializing"


@pytest.mark.parametrize("matching,reuse,consent",[(False,False,False),(True,False,False),(True,True,False)])
def test_browse_and_preparation_preserve_narrower_permissions_until_explicit_action(
        tmp_path,monkeypatch,matching,reuse,consent):
    store=Store(tmp_path)
    host,current,_=fixture(store)
    profile=get_show_profile(store,FEED)
    voices.set_capture_consent(store,FEED,profile["revision"],consent)
    profile=get_show_profile(store,FEED)
    voices.set_host_settings(store,FEED,profile["revision"],reuse,voice_matching_enabled=matching)
    before=get_show_profile(store,FEED)
    monkeypatch.setattr(voices,"analyze",lambda *a,**k:pytest.fail("narrow permissions expanded"))
    voices.host_setup(store,FEED)
    voices.reuse_hosts(store,current,lambda *a:None)
    assert get_show_profile(store,FEED)==before
    assert not store.tasks(current["id"])


def test_one_control_explicitly_grants_storage_use_without_samples_and_can_revoke(tmp_path, monkeypatch):
    store=Store(tmp_path)
    host,_,_=fixture(store)
    profile=get_show_profile(store,FEED)
    voices.set_capture_consent(store,FEED,profile["revision"],False)
    profile=get_show_profile(store,FEED)
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        before=client.get("/api/shows/hosts/setup",params={"feed":FEED}).json()
        assert not before["recognition_enabled"]
        response=client.post("/api/shows/hosts/recognition",
                             json={"feed":FEED,"revision":profile["revision"],"enabled":True})
        assert response.status_code==200,response.text
        setup=response.json()
        assert setup["recognition_enabled"] and setup["task_ids"]
        repeat=client.post("/api/shows/hosts/recognition",
                           json={"feed":FEED,"revision":setup["revision"],"enabled":True}).json()
        assert repeat["task_ids"]==setup["task_ids"]
        stopped=client.post("/api/shows/hosts/recognition",
                            json={"feed":FEED,"revision":setup["revision"],"enabled":False}).json()
        assert not any(stopped[k] for k in
                       ("recognition_enabled","enabled","auto_reuse_hosts_enabled","host_fingerprint_consent"))
    task=store.claim()
    monkeypatch.setattr(voices,"analyze",lambda *a,**k:pytest.fail("revoked task captured speech"))
    with pytest.raises(Conflict,match="permissions"):
        _run_task(store.root,task["id"])


def test_deliberate_existing_episode_comparison_initializes_then_applies_without_listen_confirm(tmp_path,monkeypatch):
    store=Store(tmp_path)
    host,current,_=fixture(store)
    calls=[]
    synthetic(monkeypatch,calls)
    result=voices.queue_host_comparison(store,current["id"],current["revision"])
    assert result["status"]=="queued"
    task=store.claim()
    _run_task(store.root,task["id"])
    assigned=store.get(current["id"])
    assert assigned["speakers"][0]["person_id"]==host["id"]
    assert assigned["speakers"][0]["portrait_confirmed"]
    assert not assigned["speakers"][1]["person_id"]
    assert len(calls)==1


@pytest.mark.parametrize("final",[False,True])
def test_interactive_and_batch_preparation_share_automatic_initialization(tmp_path,monkeypatch,final):
    from rss2vid_local import workflow
    from rss2vid_local.readiness import SpeakerHold
    store=Store(tmp_path)
    host,current,_=fixture(store)
    source=store.job_dir(current["id"])/"synthetic.audio"
    source.write_bytes(b"synthetic lawful placeholder; not decoded")
    current.update(source=source.name,source_hash=file_hash(source),
                   cues=[Cue(start_us=0,end_us=120_000_000,text="Synthetic speech").model_dump()],
                   diarization={"ready":True})
    store.save_pipeline(current)
    calls=[]
    synthetic(monkeypatch,calls)
    monkeypatch.setattr(workflow,"render",lambda *a:{"synthetic":True})
    if final:
        # The unknown guest holds final output even though the host auto-applies.
        with pytest.raises(SpeakerHold):
            workflow.prepare_episode(store,current["id"],lambda *a:None,final=True)
    else:
        workflow.prepare_episode(store,current["id"],lambda *a:None)
    assert store.get(current["id"])["speakers"][0]["person_id"]==host["id"]
    assert not store.get(current["id"])["speakers"][1]["person_id"]
    assert len(calls)==1


def test_names_and_photos_do_not_enroll_hosts(tmp_path):
    from rss2vid_local.audio import SHOW_FEED
    store=Store(tmp_path)
    for name in ("Arman","Akhil","A guest"):
        assert add_person(store,SHOW_FEED,name,picture(),True)["recurring_host"] is False


def test_concurrent_preparations_do_not_capture_the_same_host_twice(tmp_path,monkeypatch):
    store=Store(tmp_path)
    _,_,choices=fixture(store)
    calls=[]
    def analyze(store,value,progress,**kwargs):
        calls.append(value["id"])
        if len(calls)==1:
            learning.initialize(Store(tmp_path),FEED,progress)
        voices.remember_reference(store,value,kwargs["speaker_id"],evidence([1.,0.,0.]),
                                  consent=True,profile_revision=kwargs["profile_revision"])
    monkeypatch.setattr(voices,"analyze",analyze)
    learning.initialize(store,FEED,lambda *a:None)
    assert calls==[choices[-1]["id"]]


def test_stale_queue_anchor_does_not_prevent_automatic_alternate_source(tmp_path,monkeypatch):
    store=Store(tmp_path)
    _,_,choices=fixture(store)
    profile=get_show_profile(store,FEED)
    result=learning.set_recognition(store,FEED,profile["revision"],True)
    task=store.claim()
    assert task["id"]==result["task_ids"][0]
    changed=store.get(task["job_id"])
    changed["source_issue"]="Original source missing or changed; synthetic fixture"
    store.save_pipeline(changed)
    calls=[]
    synthetic(monkeypatch,calls,failures={changed["id"]:ValueError(changed["source_issue"])})
    _run_task(store.root,task["id"])
    assert calls==[choices[-1]["id"],choices[-2]["id"]]
    assert voices.host_setup(store,FEED)["setup_complete"]


def test_two_hosts_two_saved_guests_and_unknown_only_strong_hosts_auto_apply(tmp_path,monkeypatch):
    store=Store(tmp_path)
    people=[add_person(store,FEED,name,picture(),True) for name in
            ("First host","Second host","First former guest","Second former guest")]
    vectors={p["id"]:[float(i==j) for j in range(5)] for i,p in enumerate(people)}
    profile=get_show_profile(store,FEED)
    voices.set_settings(store,FEED,profile["revision"],True,[p["id"] for p in people[:2]])
    profile=get_show_profile(store,FEED)
    voices.set_host_settings(store,FEED,profile["revision"],True)
    for i,person in enumerate(people):
        source,_=human_sample(store,person,f"identified-{i}")
        if i>=2:
            voices.remember_reference(store,source,source["speakers"][0]["id"],
                                      evidence(vectors[person["id"]]),consent=True)
    profile=get_show_profile(store,FEED)
    voices.set_capture_consent(store,FEED,profile["revision"],True)
    current=job(store,"five-voices")
    current.update(duration_us=120e6,speakers=[
        Speaker(id=str(i+1)*32,label=f"Speaker {i+1}").model_dump() for i in range(5)],
        speaker_turns=[{"id":str(i+5)*32,"speaker_id":str(i+1)*32,"start_us":i*24_000_000,
                        "end_us":(i+1)*24_000_000,"confirmed":False} for i in range(5)])
    store.save_pipeline(current)
    captured=[]
    def analyze(store,value,progress,**kwargs):
        if kwargs.get("speaker_id"):
            group=next(g for g in value["speakers"] if g["id"]==kwargs["speaker_id"])
            captured.append(group["person_id"])
            voices.remember_reference(store,value,group["id"],evidence(vectors[group["person_id"]]),
                                      consent=True,profile_revision=kwargs["profile_revision"])
        else:
            for identity in kwargs["group_ids"]:
                index=int(identity[0])-1
                vector=vectors[people[index]["id"]] if index<4 else [0.,0.,0.,0.,1.]
                voices.cache_evidence(store,value,identity,evidence(vector))
    monkeypatch.setattr(voices,"analyze",analyze)
    assigned=voices.reuse_hosts(store,current,lambda *a:None)
    assert set(captured)=={p["id"] for p in people[:2]}
    for group,person in zip(assigned["speakers"][:2],people):
        assert group["person_id"]==person["id"] and group["name"]==person["name"]
        assert group["portrait"]==person["portrait"] and group["confirmed"] and group["portrait_confirmed"]
    assert all(not g["person_id"] for g in assigned["speakers"][2:])
    assert len(voices.describe(store,assigned)["mapped_groups"])==2
    assert len(get_show_profile(store,FEED)["people"])==4  # Former guests still manually available.


def test_forget_is_not_undone_by_combined_control_or_prepare_only_explicit_restore(tmp_path,monkeypatch):
    store=Store(tmp_path)
    host,current,_=fixture(store)
    calls=[]
    synthetic(monkeypatch,calls)
    learning.initialize(store,FEED,lambda *a:None)
    reference=voices.host_setup(store,FEED)["hosts"][0]["references"][0]["id"]
    voices.forget_reference(store,FEED,reference)
    profile=get_show_profile(store,FEED)
    result=learning.set_recognition(store,FEED,profile["revision"],True)
    assert not result["task_ids"]
    assert result["hosts"][0]["auto_capture_suppressed"]
    voices.reuse_hosts(store,current,lambda *a:None)
    assert len(calls)==1
    restored=learning.set_recognition(store,FEED,profile["revision"],True,restore_hosts=[host["id"]])
    assert restored["task_ids"]
    task=store.claim()
    _run_task(store.root,task["id"])
    assert len(calls)==2 and voices.host_setup(store,FEED)["setup_complete"]


def test_model_error_is_actionable_without_implicit_expensive_retry(tmp_path,monkeypatch):
    store=Store(tmp_path)
    _,_,choices=fixture(store)
    calls=[]
    synthetic(monkeypatch,calls,failures={choices[-1]["id"]:ValueError("Pinned local model missing")})
    with pytest.raises(ValueError,match="model missing"):
        learning.initialize(store,FEED,lambda *a:None)
    host=voices.host_setup(store,FEED)["hosts"][0]
    assert host["initialization"]["status"]=="error" and "attention" in host["initialization"]["reason"]
    learning.initialize(Store(tmp_path),FEED,lambda *a:None)
    assert len(calls)==1


def test_existing_legacy_capture_uses_new_fallback_with_saved_show_consent_without_requeue(tmp_path,monkeypatch):
    store=Store(tmp_path)
    _,_,choices=fixture(store)
    profile=get_show_profile(store,FEED)
    selected=voices.host_setup(store,FEED)["hosts"][0]["candidates"][0]
    original=voices.queue_host_setup(store,FEED,profile["revision"],[
        {k:selected[k] for k in ("person_id","job_id","speaker_id","revision")}],consent=True)
    source=store.get(selected["job_id"])
    store.edit(source["id"],source["revision"],{"title":"Unrelated title correction while queued"})
    calls=[]
    synthetic(monkeypatch,calls,failures={choices[-1]["id"]:voices.InsufficientVoice("noisy")})
    task=store.claim()
    assert task["id"]==original["task_ids"][0]
    _run_task(store.root,task["id"])
    assert calls==[choices[-1]["id"],choices[-2]["id"]]
    assert voices.host_setup(store,FEED)["setup_complete"]
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]==1


def test_interrupted_capture_is_not_stuck_preparing_and_resume_consumes_next_candidate(tmp_path,monkeypatch):
    store=Store(tmp_path)
    _,_,choices=fixture(store)
    profile=get_show_profile(store,FEED)
    learning.set_recognition(store,FEED,profile["revision"],True)
    calls=[]
    def interrupted(store,value,*args,**kwargs):
        calls.append(value["id"])
        raise RuntimeError("Synthetic interruption")
    monkeypatch.setattr(voices,"analyze",interrupted)
    task=store.claim()
    with pytest.raises(RuntimeError,match="interruption"):
        _run_task(store.root,task["id"])
    host=voices.host_setup(store,FEED)["hosts"][0]
    assert host["initialization"]["status"]=="error" and "interrupted" in host["initialization"]["reason"]
    assert not host["learning_available"]
    synthetic(monkeypatch,calls)
    learning.initialize(store,FEED,lambda *a:None)
    assert calls==[choices[-1]["id"],choices[-2]["id"]]
    assert voices.host_setup(store,FEED)["setup_complete"]
