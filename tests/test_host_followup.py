import copy
import json

import pytest
from fastapi.testclient import TestClient

from rss2vid_local import host_followup as followup, host_initialization as learning, voice_matching as voices
from rss2vid_local.api import create_app
from rss2vid_local.models import Cue, Speaker, file_hash
from rss2vid_local.profiles import add_person, assign_person, get_show_profile
from rss2vid_local.store import Conflict, Store
from rss2vid_local.worker import _run_task
from test_host_capture import empty_references
from test_host_setup import human_sample
from test_profiles import FEED, job, picture
from test_voice_matching import allow_reuse, evidence, host_fixture


TITLE = "Existing synthetic held interview"


def scenario(root, *, references=True):
    store = Store(root)
    first, _, current = host_fixture(store)
    allow_reuse(store, first)
    second = add_person(store, FEED, "Second recurring host", picture(), True)
    profile = get_show_profile(store, FEED)
    voices.set_host_settings(store, FEED, profile["revision"], True,
                             recurring_hosts=[first["id"], second["id"]])
    empty_references(store)
    hosts = [first, second]
    samples = [human_sample(store, person, f"confirmed-{i}")[0] for i, person in enumerate(hosts)]
    profile = get_show_profile(store, FEED)
    voices.set_capture_consent(store, FEED, profile["revision"], True)
    if references:
        for i, sample in enumerate(samples):
            voices.remember_reference(store, sample, sample["speakers"][0]["id"],
                                      evidence([float(i == j) for j in range(3)]), consent=True)
    source = store.job_dir(current["id"]) / "synthetic.audio"
    source.write_bytes(b"Synthetic fixture only; never decoded")
    current.update(title=TITLE, source=source.name, source_hash=file_hash(source), duration_us=240_000_000,
        speakers=[Speaker(id=letter*32, label=f"Speaker {i+1}").model_dump() for i, letter in enumerate("cde")],
        cues=[Cue(start_us=i*80_000_000, end_us=(i+1)*80_000_000,
                  speaker_id=letter*32, text="Synthetic speech").model_dump() for i, letter in enumerate("cde")],
        speaker_turns=[{"id":str(i+1)*32,"speaker_id":letter*32,"start_us":i*80_000_000,
                        "end_us":(i+1)*80_000_000,"confirmed":False} for i, letter in enumerate("cde")],
        workflow={"phase":"held","auto_preview":False})
    store.save_pipeline(current)
    return store, hosts, store.get(current["id"])


def analysis(hosts, calls):
    vectors = {person["id"]:[float(i == j) for j in range(3)] for i, person in enumerate(hosts)}
    def analyze(store, value, progress, **kwargs):
        if kwargs.get("speaker_id"):
            group = next(g for g in value["speakers"] if g["id"] == kwargs["speaker_id"])
            calls.append(("capture", group["person_id"]))
            voices.remember_reference(store, value, group["id"], evidence(vectors[group["person_id"]]),
                                      consent=True, profile_revision=kwargs["profile_revision"])
        else:
            for identity in kwargs["group_ids"]:
                calls.append(("compare", identity))
                vector = [1.,0.,0.] if identity=="c"*32 else [0.,1.,0.] if identity=="d"*32 else [0.,0.,1.]
                voices.cache_evidence(store, value, identity, evidence(vector))
    return analyze


def assert_matched(store, hosts, identity):
    value = store.get(identity)
    for group, person in zip(value["speakers"][:2], hosts):
        assert group["person_id"]==person["id"] and group["name"]==person["name"]
        assert group["confirmed"] and group["portrait_confirmed"] and group["portrait"]==person["portrait"]
    assert not value["speakers"][2]["person_id"]
    assert value["workflow"]["phase"]=="held"
    assert not store.artifacts(identity)
    return value


def test_guest_grouping_and_other_audio_are_reversible_and_name_guest_once(tmp_path, monkeypatch):
    store, hosts, current = scenario(tmp_path)
    identities = [f"{i+6:032x}" for i in range(4)]
    for i, identity in enumerate(identities):
        current["speakers"].append(Speaker(id=identity,label=f"Speaker {i+4}").model_dump())
        current["speaker_turns"].append({"id":f"{i+20:032x}","speaker_id":identity,
            "start_us":(180+i*12)*1_000_000,"end_us":(190+i*12)*1_000_000,"confirmed":False})
    store.save_pipeline(current)
    def compare(store, value, progress, **kwargs):
        vectors = {"c"*32:[1.,0.,0.,0.],"d"*32:[0.,1.,0.,0.],"e"*32:[0.,0.,1.,0.],
            identities[0]:[0.,0.,1.,0.],identities[1]:[0.,0.,0.,1.],
            identities[2]:[.707,0.,.707,0.],identities[3]:[1.,0.,0.,0.]}
        # References in scenario have 3 dimensions; keep its first two vectors compatible.
        with store.connection() as db:
            for row in db.execute("SELECT id,data FROM voice_references").fetchall():
                data=json.loads(row["data"])
                data["vectors"]=[vector+[0.] for vector in data["vectors"]]
                if data.get("prototype"):data["prototype"] += [0.]
                db.execute("UPDATE voice_references SET data=? WHERE id=?",(json.dumps(data),row["id"]))
        for identity in kwargs["group_ids"]:
            voices.cache_evidence(store,value,identity,evidence(vectors[identity]))
    # Prepare synthetic evidence before the reference-generation CAS is captured.
    compare(store,current,lambda *_:None,group_ids=[g["id"] for g in current["speakers"]])
    monkeypatch.setattr(voices,"analyze",lambda *a,**k:pytest.fail("All evidence is cached"))
    result=voices.reuse_hosts(store,store.get(current["id"]),lambda *_:None)
    groups={g["id"]:g for g in result["speakers"]}
    assert groups[identities[0]]["same_voice_as"]=="e"*32
    assert groups[identities[1]]["not_main"]
    assert not groups[identities[2]]["not_main"] and not groups[identities[2]]["person_id"]
    assert groups[identities[3]]["person_id"]==hosts[0]["id"]
    guest=add_person(store,FEED,"Named interview guest",picture(),True)
    result=assign_person(store,result["id"],result["revision"],"e"*32,guest["id"])
    assert all(next(g for g in result["speakers"] if g["id"]==identity)["person_id"]==guest["id"]
               for identity in ["e"*32,identities[0]])
    restored=[{**g,"not_main":False} if g["id"]==identities[1] else g for g in result["speakers"]]
    result=store.edit(result["id"],result["revision"],{"speakers":restored})
    assert not next(g for g in voices.reuse_hosts(store,result,lambda *_:None)["speakers"]
                    if g["id"]==identities[1])["not_main"]

def test_capture_completion_automatically_matches_existing_held_episode_and_survives_reload(tmp_path, monkeypatch):
    store, hosts, current = scenario(tmp_path, references=False)
    calls = []
    monkeypatch.setattr(voices,"analyze",analysis(hosts,calls))
    profile = get_show_profile(store, FEED)
    learning.set_recognition(store, FEED, profile["revision"], True)
    capture = store.claim()
    _run_task(store.root, capture["id"])
    assert store.tasks(current["id"])[0]["kind"]=="voice-match"
    assert voices.describe(store, store.get(current["id"]))["comparison"]["automatic_followup"]["state"]=="queued"
    comparison = store.claim()
    _run_task(store.root, comparison["id"])
    assert_matched(Store(tmp_path), hosts, current["id"])
    assert len([c for c in calls if c[0]=="capture"])==2
    assert len([c for c in calls if c[0]=="compare"])==3
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as client:
        for _ in range(3):
            result = client.get(f"/api/jobs/{current['id']}?editor=true")
            assert result.status_code==200,result.text
            assert result.json()["voice_matching"]["comparison"]["automatic_followup"]["state"]=="complete"
            assert followup.reconcile(Store(tmp_path))==[]
    assert len(calls)==5 and len(store.tasks(current["id"]))==1


def test_upgrade_normal_worker_reconciles_already_current_references_without_get_trigger(tmp_path, monkeypatch):
    from rss2vid_local import worker
    store, hosts, current = scenario(tmp_path)
    calls = []
    monkeypatch.setattr(voices,"analyze",analysis(hosts,calls))
    assert store.tasks(current["id"])==[]
    assert voices.describe(store,current)["comparison"]["automatic_followup"]["state"]=="pending"
    assert store.tasks(current["id"])==[]  # Reading does not schedule.
    claimed = []
    original = Store.claim
    class StopLoop(Exception):
        pass
    def claim(self, **kwargs):
        task = original(self, **kwargs)
        if not task:
            return None
        assert task and task["kind"]=="voice-match"
        claimed.append(task)
        raise StopLoop
    with monkeypatch.context() as patch:
        patch.setattr(Store,"claim",claim)
        with pytest.raises(StopLoop):
            worker._work_loop(tmp_path,None)
    _run_task(store.root,claimed[0]["id"])
    assert_matched(Store(tmp_path),hosts,current["id"])
    for _ in range(5):
        assert followup.reconcile(Store(tmp_path))==[]
    assert len(calls)==3 and len(store.tasks(current["id"]))==1
    with store.connection() as db:
        db.execute("UPDATE jobs SET data=json_set(data,'$.source_epoch',1) WHERE id=?",(current["id"],))
    # Restoring identical acoustic data with prior completed attempts must not display endless pending work.
    assert voices.describe(store,store.get(current["id"]))["comparison"]["automatic_followup"]["state"]=="complete"
    assert followup.reconcile(store)==[]


def test_followup_bounds_busy_deferral_and_no_extra_pass_for_remaining_groups(tmp_path,monkeypatch):
    store,hosts,current=scenario(tmp_path)
    monkeypatch.setattr(followup,"EPISODE_LIMIT",2)
    monkeypatch.setattr(followup,"QUEUE_LIMIT",1)
    others=[]
    for i in range(3):
        other=job(store,f"prepared-{i}")
        other.update({k:copy.deepcopy(current[k]) for k in
                      ("workflow","source","source_hash","duration_us","speakers","speaker_turns","cues")})
        store.save_pipeline(other)
        (store.job_dir(other["id"])/other["source"]).write_bytes(b"Synthetic fixture only; never decoded")
        others.append(other)
    busy=store.enqueue(others[-1]["id"],"workflow",{})
    first=followup.reconcile(store)
    assert len(first)==1 and not store.tasks(current["id"])
    store.finish(busy,"succeeded")
    second=followup.reconcile(store)
    assert len(second)==1
    assert store.tasks(others[-1]["id"])[0]["kind"]=="voice-match"
    for task in first+second:
        store.finish(task,"failed","Synthetic model unavailable")
    for _ in range(4):
        assert followup.reconcile(store)==[]
    assert len(get_show_profile(store,FEED)["host_comparison_followup"]["jobs"])==2


def test_policy_upgrade_rechecks_cached_abstentions_once_without_reencoding_missing_speech(tmp_path,monkeypatch):
    store, hosts, current = scenario(tmp_path)
    calls = []
    original_best = voices.best_match
    def legacy_best(query, references, *, automatic=False):
        return None if automatic else original_best(query, references)
    def analyze(store, value, progress, **kwargs):
        for identity in kwargs["group_ids"]:
            if identity == "e"*32:
                continue
            calls.append(identity)
            vector = [1.,0.,0.] if identity=="c"*32 else [0.,1.,0.]
            voices.cache_evidence(store, value, identity, evidence(vector))
    monkeypatch.setattr(voices,"AUTO_POLICY","legacy-policy",raising=False)
    monkeypatch.setattr(voices,"best_match",legacy_best)
    monkeypatch.setattr(voices,"analyze",analyze)
    assert len(followup.reconcile(store)) == 1
    _run_task(store.root,store.claim()["id"])
    with store.connection() as db:
        db.execute("UPDATE jobs SET data=json_remove(data,'$.host_reuse.policies') WHERE id=?",(current["id"],))
    assert not any(group["person_id"] for group in store.get(current["id"])["speakers"])
    monkeypatch.setattr(voices,"AUTO_POLICY","calibrated-policy")
    monkeypatch.setattr(voices,"best_match",original_best)
    assert len(followup.reconcile(store)) == 1
    _run_task(store.root,store.claim()["id"])
    assert_matched(store,hosts,current["id"])
    assert len(calls) == 2, "Policy changes must reuse evidence and leave insufficient speech alone"
    assert followup.reconcile(Store(tmp_path)) == []


def test_interrupted_comparison_rolls_back_attempt_markers_for_a_real_retry(tmp_path,monkeypatch):
    store, hosts, current = scenario(tmp_path)
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(voices,"analyze",interrupted)
    with pytest.raises(KeyboardInterrupt):
        voices.reuse_hosts(store,current,lambda *args:None)
    state = store.get(current["id"])["host_reuse"]
    assert not state["attempted"]
    assert not state.get("policies")
    calls = []
    monkeypatch.setattr(voices,"analyze",analysis(hosts,calls))
    voices.reuse_hosts(store,store.get(current["id"]),lambda *args:None)
    assert_matched(store,hosts,current["id"])


def test_group_bound_does_not_repeat_automatically_for_same_source_reference_generation(tmp_path,monkeypatch):
    store,hosts,current=scenario(tmp_path)
    current["speakers"] += [Speaker(id=f"{i:032x}",label=f"Speaker {i+1}").model_dump() for i in range(3,43)]
    store.save_pipeline(current)
    calls=[]
    monkeypatch.setattr(voices,"analyze",analysis(hosts,calls))
    followup.reconcile(store)
    _run_task(store.root,store.claim()["id"])
    assert len(calls)==voices.MAX_COMPARISON_GROUPS
    assert followup.reconcile(store)==[]
    assert voices.describe(store,store.get(current["id"]))["comparison"]["automatic_followup"]["state"]=="limit_reached"


def test_failed_followup_requires_deliberate_retry_not_idle_loop_requeue(tmp_path,monkeypatch):
    store,hosts,current=scenario(tmp_path)
    def fail(*args,**kwargs):
        raise ValueError("Synthetic local model failure")
    monkeypatch.setattr(voices,"analyze",fail)
    followup.reconcile(store)
    with pytest.raises(ValueError,match="model failure"):
        _run_task(store.root,store.claim()["id"])
    for _ in range(4):
        assert followup.reconcile(store)==[]
    assert voices.describe(store,store.get(current["id"]))["comparison"]["automatic_followup"]["state"]=="failed"
    calls=[]
    monkeypatch.setattr(voices,"analyze",analysis(hosts,calls))
    voices.queue_host_comparison(store,current["id"],current["revision"])
    _run_task(store.root,store.claim()["id"])
    assert_matched(store,hosts,current["id"])


def test_manual_assignments_and_exclusions_survive_automatic_followup(tmp_path,monkeypatch):
    store,hosts,current=scenario(tmp_path)
    guest=add_person(store,FEED,"Manually confirmed guest",picture(),True)
    current=assign_person(store,current["id"],current["revision"],"c"*32,guest["id"])
    groups=copy.deepcopy(current["speakers"])
    groups[2]["not_main"]=True
    current=store.edit(current["id"],current["revision"],{"speakers":groups})
    calls=[]
    monkeypatch.setattr(voices,"analyze",analysis(hosts,calls))
    followup.reconcile(store)
    _run_task(store.root,store.claim()["id"])
    saved=store.get(current["id"])
    assert saved["speakers"][0]["person_id"]==guest["id"]
    assert saved["speakers"][1]["person_id"]==hosts[1]["id"]
    assert saved["speakers"][2]["not_main"] and not saved["speakers"][2]["person_id"]
    assert calls==[("compare","d"*32)]


def test_correction_during_comparison_abstains_then_explicit_retry_can_use_fresh_cache(tmp_path,monkeypatch):
    store,hosts,current=scenario(tmp_path)
    guest=add_person(store,FEED,"Manual correction",picture(),True)
    original=analysis(hosts,[])
    def correct(store,value,progress,**kwargs):
        original(store,value,progress,**kwargs)
        assign_person(store,value["id"],value["revision"],"c"*32,guest["id"])
    monkeypatch.setattr(voices,"analyze",correct)
    followup.reconcile(store)
    with pytest.raises(Conflict,match="Episode changed"):
        _run_task(store.root,store.claim()["id"])
    saved=store.get(current["id"])
    assert saved["speakers"][0]["person_id"]==guest["id"] and not saved["speakers"][1]["person_id"]
    assert followup.reconcile(store)==[]
    monkeypatch.setattr(voices,"analyze",lambda *a,**k:pytest.fail("fresh cached evidence was decoded again"))
    voices.queue_host_comparison(store,saved["id"],saved["revision"])
    _run_task(store.root,store.claim()["id"])
    assert store.get(current["id"])["speakers"][0]["person_id"]==guest["id"]
    assert store.get(current["id"])["speakers"][1]["person_id"]==hosts[1]["id"]


@pytest.mark.parametrize("change",["revoke","source","references","guest_only"])
def test_missing_permission_stale_or_non_host_references_do_not_enqueue_or_apply(tmp_path,monkeypatch,change):
    store,hosts,current=scenario(tmp_path)
    monkeypatch.setattr(voices,"analyze",lambda *a,**k:pytest.fail("invalid followup read audio"))
    if change=="revoke":
        profile=get_show_profile(store,FEED)
        voices.set_capture_consent(store,FEED,profile["revision"],False)
    elif change=="source":
        (store.job_dir(current["id"])/current["source"]).unlink()
    elif change=="guest_only":
        profile=get_show_profile(store,FEED)
        voices.set_host_settings(store,FEED,profile["revision"],True,recurring_hosts=[])
    else:
        with store.connection() as db:
            db.execute("UPDATE voice_references SET data=json_set(data,'$.fingerprint','stale')")
    assert followup.reconcile(store)==[] and store.tasks(current["id"])==[]


def test_queued_followup_revocation_and_source_revision_changes_need_explicit_retry(tmp_path,monkeypatch):
    store,hosts,current=scenario(tmp_path)
    followup.reconcile(store)
    profile=get_show_profile(store,FEED)
    voices.set_capture_consent(store,FEED,profile["revision"],False)
    monkeypatch.setattr(voices,"analyze",lambda *a,**k:pytest.fail("revoked task read audio"))
    with pytest.raises(Conflict,match="permission"):
        _run_task(store.root,store.claim()["id"])
    profile=get_show_profile(store,FEED)
    voices.set_capture_consent(store,FEED,profile["revision"],True)
    assert followup.reconcile(store)==[]
    with store.connection() as db:
        db.execute("UPDATE jobs SET data=json_set(data,'$.source_epoch',1) WHERE id=?",(current["id"],))
    assert len(followup.reconcile(store))==1  # A genuinely new source generation, not a retry loop.
