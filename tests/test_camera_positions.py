import pytest


def test_anonymous_tracking_never_swaps_people_at_a_crossing():
    from rss2vid_local.camera_position_detection import associate
    before=[{"id":"left","rect":[.1,.2,.2,.3]},{"id":"right","rect":[.7,.2,.2,.3]}]
    moved=[[.12,.2,.2,.3],[.68,.2,.2,.3]]
    assert associate(before,moved)=={"left":0,"right":1}
    assert associate(before,[[.4,.2,.2,.3],[.45,.2,.2,.3]])=={}
    assert associate(before,[[.7,.2,.2,.3],[.1,.2,.2,.3]])=={"left":1,"right":0}
    # This follows anonymous screen positions, never inferring who crossed to another seat.


def test_detection_uses_packaged_local_models_and_does_not_invent_people():
    import numpy as np
    from rss2vid_local.camera_position_detection import detect
    assert detect(np.zeros((180,320,3),dtype=np.uint8))==[]


def test_speaking_motion_requires_real_confirmation_and_a_clear_margin():
    from rss2vid_local.camera_speaking_motion import association
    speech={"one":[1,1,1,0,0,0,1,1,1,0,0,0]*5,
            "two":[0,0,0,1,1,1,0,0,0,1,1,1]*5}
    motion={"left":speech["one"],"right":speech["two"]}
    assert association(speech,motion,confirmed_samples=2)["mode"]=="suggested"
    result=association(speech,motion,confirmed_samples=3)
    assert result["mode"]=="automatic" and result["people"]=={"one":"left","two":"right"}
    assert association(speech,{"left":speech["one"],"right":speech["one"]},
                       confirmed_samples=9)["mode"]=="review"
    assert association(speech,{"left":[1]*60,"right":[1]*60},confirmed_samples=9)["mode"]=="review"


def test_motion_evidence_rejects_mismatched_clocks_and_nonfinite_values():
    from rss2vid_local.camera_speaking_motion import association
    with pytest.raises(ValueError,match="aligned"):
        association({"person":[1,0]*8},{"track":[1,0]},confirmed_samples=3)
    with pytest.raises(ValueError,match="finite"):
        association({"person":[1,0]*8},{"track":[float("nan")]*16},confirmed_samples=3)


def _recorded(store,tmp_path,monkeypatch,index=0):
    import json
    from rss2vid_local import camera
    job=store.create({"feed":"https://example.org/camera","guid":str(index),
                      "url":f"https://example.org/{index}.mp3","title":"Synthetic seating test"})
    job.update(source_hash="a"*64,duration_us=20_000_000,
               speakers=[{"id":"1"*32,"person_id":"2"*32,"name":"Test person","confirmed":True}])
    store.save_pipeline(job)
    path=tmp_path/f"synthetic-camera-{index}.mov"
    path.write_bytes(b"synthetic camera "+str(index).encode())
    monkeypatch.setattr(camera,"probe_recording",lambda p:{"name":p.name,"title":"","capture_time":None,
        "duration_us":20_000_000,"video_start_us":0,"video_end_us":20_000_000})
    recording=camera.register(store,job["episode"]["feed"],path)
    alignment={"source_hash":job["source_hash"],"start_us":0,"end_us":20_000_000,"offset_us":0}
    with store.connection() as db:
        db.execute("INSERT INTO camera_links VALUES(?,?,?)",(job["id"],recording["id"],json.dumps(alignment)))
    return store.get(job["id"])


def _analysis(store,job):
    from PIL import Image
    from rss2vid_local.camera_positions import context_key
    key=context_key(job)
    frame=f"camera-position-{key}.png"
    Image.new("RGB",(640,360)).save(store.job_dir(job["id"])/frame)
    return {"source_key":key,"frame":{"name":frame,"width":640,"height":360},
            "tracks":[{"id":"left","rect":[.1,.2,.2,.3],"points":[]}],"suggestions":{}}


def test_seating_is_source_bound_and_confirmations_count_distinct_recordings(tmp_path,monkeypatch):
    from rss2vid_local.store import Store,Conflict
    from rss2vid_local import camera_positions as positions
    store=Store(tmp_path/"studio")
    for index in range(3):
        job=_recorded(store,tmp_path,monkeypatch,index)
        analysis=_analysis(store,job)
        positions.publish(store,job["id"],analysis,expected_revision=0)
        state=positions.save(store,job["id"],revision=1,source_key=analysis["source_key"],
                             assignments={"left":"2"*32})
        assert state["confirmed_samples"]==index+1
        assert state["origin"]=="manual"
        again=positions.save(store,job["id"],revision=state["revision"],source_key=analysis["source_key"],
                             assignments={"left":"2"*32})
        assert again["confirmed_samples"]==index+1
        with pytest.raises(Conflict):
            positions.save(store,job["id"],revision=1,source_key=analysis["source_key"],
                           assignments={"left":"2"*32})
    current=store.get(job["id"])
    current.update(source_hash="b"*64)
    store.save_pipeline(current)
    assert store.get(job["id"])["camera_positions"]["state"]=="unavailable"
    with pytest.raises(Conflict):
        positions.save(store,job["id"],revision=again["revision"],source_key=analysis["source_key"],
                       assignments={"left":"2"*32})


def test_seating_rejects_unknown_people_and_analysis_cannot_overwrite_a_human_map(tmp_path,monkeypatch):
    from rss2vid_local.store import Store,Conflict
    from rss2vid_local import camera_positions as positions
    store=Store(tmp_path/"studio");job=_recorded(store,tmp_path,monkeypatch)
    analysis=_analysis(store,job);positions.publish(store,job["id"],analysis,expected_revision=0)
    with pytest.raises(ValueError,match="confirmed"):
        positions.save(store,job["id"],revision=1,source_key=analysis["source_key"],
                       assignments={"left":"unknown"})
    state=positions.save(store,job["id"],revision=1,source_key=analysis["source_key"],
                         assignments={"left":"2"*32})
    with pytest.raises(Conflict):
        positions.publish(store,job["id"],analysis,expected_revision=1)
    assert store.get(job["id"])["camera_positions"]["assignments"]=={"left":"2"*32}
    assert store.get(job["id"])["camera_positions"]["revision"]==state["revision"]


def test_sampling_is_bounded_and_never_uses_unverified_camera_gaps():
    from rss2vid_local.camera_position_analysis import sample_windows
    job={"brand":{"accent":"#83e6c2"},"duration_us":400_000_000,"cues":[],
         "speakers":[{"id":"voice","person_id":"person","name":"One person","confirmed":True}],
         "speaker_turns":[{"speaker_id":"voice","start_us":i*10_000_000,"end_us":i*10_000_000+4_000_000}
                          for i in range(40)],
         "camera":{"alignment":{"start_us":0,"end_us":400_000_000,"spans":[
             {"start_us":0,"end_us":90_000_000},{"start_us":210_000_000,"end_us":400_000_000}]}}}
    windows=sample_windows(job)
    assert len(windows["identity"])<=12 and len(windows["labels"])<=24
    assert sum(b-a for a,b in windows["identity"])<=60_000_000
    assert sum(b-a for a,b in set(windows["identity"]+windows["labels"]))<=60_000_000
    assert all(0<=a<b<=90_000_000 or 210_000_000<=a<b<=400_000_000
               for a,b in windows["identity"]+windows["labels"])


def test_automatic_associations_require_three_distinct_human_recordings_and_never_count_themselves(tmp_path,monkeypatch):
    from rss2vid_local.store import Store
    from rss2vid_local import camera_positions as positions
    from rss2vid_local.camera_position_analysis import voice_key
    store=Store(tmp_path/"studio")
    for index in range(3):
        job=_recorded(store,tmp_path,monkeypatch,index)
        analysis=_analysis(store,job)
        analysis.update(voice_key=voice_key(job),
                        association={"mode":"automatic","people":{"2"*32:"left"},"score":.9,"margin":.7})
        state=positions.publish(store,job["id"],analysis,expected_revision=0)
        assert state["origin"]=="unconfirmed" and state["assignments"]=={}
        positions.save(store,job["id"],revision=state["revision"],source_key=analysis["source_key"],
                       assignments={"left":"2"*32})
    job=_recorded(store,tmp_path,monkeypatch,3)
    analysis=_analysis(store,job)
    analysis.update(voice_key=voice_key(job),
                    association={"mode":"automatic","people":{"2"*32:"left"},"score":.9,"margin":.7})
    state=positions.publish(store,job["id"],analysis,expected_revision=0)
    assert state["origin"]=="automatic" and state["assignments"]=={"left":"2"*32}
    assert state["confirmed_samples"]==3
    state=positions.save(store,job["id"],revision=state["revision"],source_key=analysis["source_key"],
                         assignments={})
    assert state["assignments"]=={} and state["confirmed_samples"]==3


def test_voice_changes_reject_stale_analysis_and_do_not_erase_a_manual_map(tmp_path,monkeypatch):
    from rss2vid_local.store import Store,Conflict
    from rss2vid_local import camera_positions as positions
    from rss2vid_local.camera_position_analysis import voice_key
    store=Store(tmp_path/"studio")
    job=_recorded(store,tmp_path,monkeypatch)
    analysis=_analysis(store,job)
    analysis["voice_key"]=voice_key(job)
    positions.publish(store,job["id"],analysis,expected_revision=0)
    state=positions.save(store,job["id"],revision=1,source_key=analysis["source_key"],assignments={"left":"2"*32})
    current=store.get(job["id"])
    current["speaker_turns"]=[{"id":"3"*32,"speaker_id":"1"*32,"start_us":0,"end_us":2_000_000}]
    store.save_pipeline(current)
    with pytest.raises(Conflict,match="Speaker decisions"):
        positions.publish(store,job["id"],analysis,expected_revision=state["revision"])
    assert store.get(job["id"])["camera_positions"]["assignments"]=={"left":"2"*32}


def test_worker_reconciliation_reads_persisted_tasks_without_editor_decoration(tmp_path,monkeypatch):
    from rss2vid_local.store import Store
    from rss2vid_local.camera_position_analysis import reconcile
    store=Store(tmp_path/"studio")
    job=_recorded(store,tmp_path,monkeypatch)
    assert "tasks" not in job
    assert reconcile(store)
    tasks=store.tasks(job["id"])
    assert len(tasks)==1 and tasks[0]["kind"]=="camera-positions"
    assert reconcile(store) is False
    assert store.tasks(job["id"])==tasks


def test_geometric_following_tracks_translation_but_rejects_a_blank_cut():
    import cv2
    import numpy as np
    from rss2vid_local.camera_position_detection import follow
    before=np.random.default_rng(42).integers(0,255,(180,320),dtype=np.uint8)
    after=cv2.warpAffine(before,np.float32([[1,0,4],[0,1,2]]),(320,180))
    rect=follow(before,after,[.2,.2,.3,.4])
    assert rect[:2]==pytest.approx([.2+4/320,.2+2/180],abs=.004)
    assert follow(before,np.zeros_like(before),[.2,.2,.3,.4]) is None


def test_position_routes_are_revision_checked_keep_geometry_off_editor_polling_and_use_quick_lane(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from rss2vid_local.api import create_app
    from rss2vid_local import camera_positions as positions
    from rss2vid_local.task_lanes import lane
    app=create_app(tmp_path/"studio",port=9886,start_worker=False)
    store=app.state.store
    job=_recorded(store,tmp_path,monkeypatch)
    analysis=_analysis(store,job)
    analysis["tracks"][0]["points"]=[{"time_us":0,"rect":[.1,.2,.2,.3],"trusted":True}]
    positions.publish(store,job["id"],analysis,expected_revision=0)
    origin="http://127.0.0.1:9886"
    client=TestClient(app,base_url=origin,headers={"origin":origin},client=("127.0.0.1",50000))
    url=f"/api/library/jobs/{job['id']}/camera/positions"
    document=f"/api/jobs/{job['id']}?editor=true"
    before=client.get(document)
    assert "points" not in before.json()["camera_positions"]["tracks"][0]
    assert client.get(url+"/frame").headers["content-type"]=="image/png"
    payload={"revision":1,"source_key":analysis["source_key"],"assignments":{"left":"2"*32}}
    assert client.post(url,json=payload,headers={"origin":"https://example.org"}).status_code==403
    assert client.post(url,json={**payload,"assignments":{"left":"unknown"}}).status_code==400
    assert client.post(url,json=payload).status_code==200
    assert client.get(document,headers={"if-none-match":before.headers["etag"]}).status_code==200
    assert client.post(url,json=payload).status_code==409
    store.enqueue(job["id"],"transcript-refresh",{})
    result=client.post(url+"/analyze",json={"revision":2,"source_key":analysis["source_key"]})
    assert result.status_code==200 and lane("camera-positions","{}")=="interactive"
    assert store.claim(lane="interactive")["id"]==result.json()["task_id"]
