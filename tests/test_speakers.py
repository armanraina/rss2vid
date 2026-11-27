import copy

import pytest

from rss2vid_local.models import Cue, Clip
from rss2vid_local.pipeline import render_key, snapshot
from rss2vid_local.store import Store, Conflict

A, B = "a" * 32, "b" * 32


@pytest.fixture
def grouped(tmp_path):
    store = Store(tmp_path)
    job = store.create({"feed": "f", "url": "u", "title": "Speakers"})
    groups = [{"id": identity, "label": f"Speaker {i}", "name": "", "confirmed": False}
              for i, identity in enumerate([A, B], 1)]
    cues, turns = [], []
    for start, identity, label in [(0, A, "Speaker 1"), (5, B, "Speaker 2"), (25, A, "Speaker 1")]:
        cue = Cue(start_us=start * 1_000_000, end_us=(start + 3) * 1_000_000,
                  text=f"Turn {start}", speaker=label).model_dump()
        cue["speaker_id"] = identity
        cues.append(cue)
        turns.append({"id": cue["id"], "start_us": cue["start_us"], "end_us": cue["end_us"],
                      "speaker_id": identity})
    job.update(duration_us=40_000_000, source="source.audio", source_hash="source",
               cues=cues, speakers=groups, speaker_turns=turns,
               clips=[Clip(start_us=5_000_000, end_us=20_000_000, title="Second",
                           selected=True).model_dump()])
    store.save_pipeline(job)
    return store, job


def test_global_name_propagates_without_changing_times(grouped):
    store, job = grouped
    groups = copy.deepcopy(job["speakers"])
    groups[0].update(name="Host", confirmed=True)
    saved = store.edit(job["id"], job["revision"], {"speakers": groups})
    assert [cue["speaker"] for cue in saved["cues"]] == ["Host", "Speaker 2", "Host"]
    assert [(c["start_us"], c["end_us"], c["text"]) for c in saved["cues"]] == [
        (c["start_us"], c["end_us"], c["text"]) for c in job["cues"]]
    assert saved["transcript_revision"] == job["transcript_revision"] + 1
    assert store.get(job["id"])["speakers"][0]["name"] == "Host"
    with pytest.raises(Conflict):
        store.edit(job["id"], job["revision"], {"speakers": groups})


def test_unconfirmed_group_name_is_rejected(grouped):
    store, job = grouped
    groups = copy.deepcopy(job["speakers"])
    groups[0]["name"] = "Someone"
    with pytest.raises(ValueError, match="confirm"):
        store.edit(job["id"], job["revision"], {"speakers": groups})


def test_dangling_and_duplicate_groups_are_rejected(grouped):
    store, job = grouped
    with pytest.raises(ValueError, match="group"):
        store.edit(job["id"], job["revision"], {"speakers": job["speakers"][1:]})
    with pytest.raises(ValueError, match="Duplicate"):
        store.edit(job["id"], job["revision"], {"speakers": job["speakers"] * 2})
    groups = copy.deepcopy(job["speakers"])
    groups[1]["label"] = groups[0]["label"]
    with pytest.raises(ValueError, match="Duplicate"):
        store.edit(job["id"], job["revision"], {"speakers": groups})


def test_new_group_supports_correction_without_invalidating_unaffected_outputs(grouped):
    from rss2vid_local.speakers import reassign_turn
    store, job = grouped
    before = render_key(snapshot(job, "episode", False))
    clip = render_key(snapshot(job, job["clips"][0]["id"], False))
    identity = "c" * 32
    groups = job["speakers"] + [{"id": identity, "label": "Speaker 3", "name": "", "confirmed": False}]
    added = store.edit(job["id"], job["revision"], {"speakers": groups})
    assert render_key(snapshot(added, "episode", False)) == before
    corrected = store.edit(job["id"], added["revision"],
                           reassign_turn(added, added["speaker_turns"][-1]["id"], identity))
    assert corrected["cues"][-1]["speaker"] == "Speaker 3"
    assert render_key(snapshot(corrected, "episode", False)) != before
    assert render_key(snapshot(corrected, job["clips"][0]["id"], False)) == clip
    assert corrected["speaker_turns"][-1]["start_us"] == job["speaker_turns"][-1]["start_us"]


def test_group_name_changes_only_intersecting_render_snapshots(grouped):
    store, job = grouped
    episode = render_key(snapshot(job, "episode", False))
    clip = render_key(snapshot(job, job["clips"][0]["id"], False))
    groups = copy.deepcopy(job["speakers"])
    groups[0].update(name="Host", confirmed=True)
    saved = store.edit(job["id"], job["revision"], {"speakers": groups})
    assert render_key(snapshot(saved, "episode", False)) != episode
    assert render_key(snapshot(saved, job["clips"][0]["id"], False)) == clip


def test_merge_and_reassignment_preserve_turn_times(grouped):
    from rss2vid_local.speakers import merge_groups, reassign_turn
    store, job = grouped
    corrected = store.edit(job["id"], 0, reassign_turn(job, job["speaker_turns"][0]["id"], B))
    assert corrected["cues"][0]["speaker_id"] == B
    merged = store.edit(job["id"], corrected["revision"], merge_groups(corrected, A, B))
    assert len(merged["speakers"]) == 1
    assert all(c["speaker_id"] == B for c in merged["cues"])
    assert [(t["start_us"], t["end_us"]) for t in merged["speaker_turns"]] == [
        (t["start_us"], t["end_us"]) for t in job["speaker_turns"]]
    unknown = store.edit(job["id"], merged["revision"],
                         reassign_turn(merged, merged["speaker_turns"][0]["id"], ""))
    assert unknown["cues"][0]["speaker"] == ""
    assert unknown["cues"][0]["speaker_id"] == ""


def test_mixed_cue_stays_unknown_and_manual_label_survives():
    from rss2vid_local.speakers import assign_cues
    cues = [Cue(start_us=0, end_us=4_000_000, text="Mixed").model_dump(),
            Cue(start_us=5_000_000, end_us=8_000_000, text="Legacy",
                speaker="Verified manually", confirmed=True).model_dump()]
    turns = [{"id": "c" * 32, "start_us": 0, "end_us": 2_000_000, "speaker_id": A},
             {"id": "d" * 32, "start_us": 2_000_000, "end_us": 4_000_000, "speaker_id": B}]
    result = assign_cues(cues, turns)
    assert result[0]["speaker_id"] == ""
    assert result[0]["speaker_warning"]
    assert result[1]["speaker"] == "Verified manually"
    assert result[1]["speaker_override"]


def test_samples_avoid_overlapping_voices():
    from rss2vid_local.speakers import summaries
    job = {"speakers": [{"id": A, "label": "Speaker 1", "name": "", "confirmed": False}],
           "speaker_turns": [
               {"id": "c" * 32, "start_us": 0, "end_us": 8_000_000, "speaker_id": A},
               {"id": "d" * 32, "start_us": 0, "end_us": 8_000_000, "speaker_id": B},
               {"id": "e" * 32, "start_us": 10_000_000, "end_us": 15_000_000, "speaker_id": A}]}
    samples = summaries(job)[0]["samples"]
    assert len(samples) == 1
    assert 10_000_000 <= samples[0]["start_us"] < samples[0]["end_us"] <= 15_000_000


def test_corrupt_local_model_fails_without_network(tmp_path):
    from rss2vid_local.speakers import local_models
    (tmp_path / "speaker-model.json").write_text(
        '{"path":"missing","hashes":{"model.onnx":"incorrect"}}')
    with pytest.raises(ValueError, match="model"):
        local_models(tmp_path)


def test_api_names_and_targeted_corrections_are_revision_guarded(grouped):
    from fastapi.testclient import TestClient
    from rss2vid_local.api import create_app
    store, job = grouped
    with TestClient(create_app(store.root, start_worker=False),
                    base_url="http://127.0.0.1:8765",
                    headers={"Origin": "http://127.0.0.1:8765"}) as client:
        groups = copy.deepcopy(job["speakers"])
        groups[0].update(name="Host", confirmed=True)
        url = f"/api/jobs/{job['id']}"
        changed = client.patch(url, json={"revision": 0, "speakers": groups}).json()
        assert changed["cues"][0]["speaker"] == "Host"
        response = client.post(url + "/speakers/assign", json={
            "revision": changed["revision"], "turn_id": job["speaker_turns"][0]["id"], "speaker_id": B})
        assert response.status_code == 200
        assert response.json()["cues"][0]["speaker_id"] == B
        assert client.post(url + "/speakers/merge", json={
            "revision": 0, "source_id": A, "target_id": B}).status_code == 409
        merged = client.post(url + "/speakers/merge", json={
            "revision": response.json()["revision"], "source_id": A, "target_id": B})
        assert merged.status_code == 200
        assert len(client.get(url).json()["speaker_summaries"]) == 1


def test_detect_missing_models_does_not_enqueue_work(tmp_path):
    from fastapi.testclient import TestClient
    from rss2vid_local.api import create_app
    with TestClient(create_app(tmp_path, start_worker=False),
                    base_url="http://127.0.0.1:8765",
                    headers={"Origin": "http://127.0.0.1:8765"}) as client:
        store = client.app.state.store
        job = store.create({"feed": "f", "url": "u", "title": "Speaker prerequisites"})
        job.update(source="source.audio", source_hash="hash", duration_us=2_000_000,
                   cues=[Cue(start_us=0, end_us=1_000_000, text="Hello").model_dump()])
        store.save_pipeline(job)
        response = client.post(f"/api/jobs/{job['id']}/speakers/detect", json={"revision": 0})
        assert response.status_code == 400
        assert "Speaker models missing" in response.json()["detail"]
        assert store.tasks(job["id"]) == []
