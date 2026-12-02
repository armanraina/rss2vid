import re
from copy import deepcopy

import pytest

from rss2vid_local.models import Cue
from rss2vid_local.transcript_context import vocabulary


def test_vocabulary_prioritizes_confirmed_names_and_episode_topics():
    job = {
        "title": "Municipal elections and provincial ridings",
        "episode": {"description": "<p>Kareem explains Vancouver elections.</p>"},
        "speakers": [{"name": "Uncertain Voice", "confirmed": False},
                     {"name": "Confirmed Guest", "confirmed": True}],
    }
    profile = {"people": [{"name": "Akhil", "rights_confirmed": True},
                          {"name": "Draft Person", "rights_confirmed": False}]}
    result = vocabulary(job, profile)
    assert result.startswith("Akhil, Confirmed Guest")
    assert all(term in result for term in ("Municipal", "ridings", "Kareem", "Vancouver"))
    assert "Uncertain" not in result and "Draft Person" not in result
    assert "<" not in result and "explains" in result


def test_vocabulary_is_bounded_deduplicated_and_has_no_urls():
    job = {"title": "Akhil AKHIL Akhil",
           "episode": {"description": "https://example.test/secret?key=abc <script>bad()</script> "
                       + " ".join(f"Topic{n}" for n in range(1000))}}
    result = vocabulary(job, {"people": [{"name": "Akhil", "rights_confirmed": True}]})
    assert len(result.encode("utf-8")) <= 512
    assert len(re.findall(r"\bakhil\b", result, re.I)) == 1
    assert "https" not in result and "secret" not in result and "script" not in result
    assert "bad" not in result


def test_vocabulary_handles_empty_metadata_without_inventing_hints():
    assert vocabulary({"episode": {}}, {}) == ""


def test_show_hosts_are_always_first_even_without_a_people_profile():
    from rss2vid_local.audio import SHOW_FEED
    job = {"episode":{"feed":SHOW_FEED},"title":""}
    assert vocabulary(job,{}).startswith("Arman, Akhil")
    assert vocabulary({"episode":{"feed":"https://other.example/feed"}},{}) == ""


def test_host_alias_is_word_level_reversible_and_never_touches_human_edits():
    from rss2vid_local.audio import SHOW_FEED
    from rss2vid_local.transcript_context import correct_hosts
    job = _job("Armand, welcome to the Armand and Akhil Show, not Armandine.")
    job["episode"] = {"feed":SHOW_FEED}
    old = deepcopy(job)
    changed,rejected = correct_hosts(job,eligible={job["cues"][0]["id"]})
    assert not rejected
    assert changed["cues"][0]["text"] == "Arman, welcome to the Arman and Akhil Show, not Armandine."
    assert changed["transcript_corrections"][0]["before"] == old["cues"][0]["text"]
    assert {**changed["cues"][0],"text":old["cues"][0]["text"]} == old["cues"][0]
    assert changed["speakers"] == old["speakers"]
    assert correct_hosts(job,eligible=set())[0]["cues"] == old["cues"]
    job["episode"]["feed"] = "https://other.example/feed"
    assert correct_hosts(job,eligible={job["cues"][0]["id"]})[0]["cues"] == old["cues"]


def _job(text="These writings decide the provincial election."):
    cue = Cue(start_us=1_000_000, end_us=5_000_000, text=text).model_dump()
    return {"id": "a" * 32, "revision": 4, "transcript_revision": 2, "cues": [cue],
            "speakers": [{"id": "b" * 32, "name": "Human", "not_main": True}],
            "speaker_turns": [{"speaker_id": "b" * 32, "start_us": 0, "end_us": 9_000_000}],
            "voice_passages": {"items": [{"manual": True}]}, "unclustered_decisions": {"choice": "human"},
            "visual": {"featured": ["human"]}, "clips": [{"selected": True}],
            "source_hash": "unchanged", "history": []}


def _proposal(job, before, after, **overrides):
    return {"cue_id": job["cues"][0]["id"], "before": before, "after": after,
            "confidence": 0.99, **overrides}


def test_conservative_corrections_preserve_all_voice_choices_and_caption_times():
    from rss2vid_local.transcript_context import correct
    job = _job()
    original = deepcopy(job)
    result, rejected = correct(job, [_proposal(job, "writings", "ridings")],
                               eligible={job["cues"][0]["id"]}, source="GitHub Copilot")
    assert not rejected and result["cues"][0]["text"] == "These ridings decide the provincial election."
    assert job == original
    assert {k: v for k, v in result.items() if k not in ("cues", "transcript_corrections")} == {
        k: v for k, v in original.items() if k != "cues"}
    assert {**result["cues"][0], "text": original["cues"][0]["text"]} == original["cues"][0]
    assert result["transcript_corrections"][0]["before"] == original["cues"][0]["text"]
    assert result["transcript_corrections"][0]["after"] == result["cues"][0]["text"]


@pytest.mark.parametrize(("before", "after", "confidence"), [
    ("writings", "policies", 0.99), ("writings", "ridings", 0.8),
    ("writings", "ridings and parties", 0.99), ("missing", "ridings", 0.99),
    ("These", "Those", 0.99),
])
def test_unsafe_ambiguous_or_paraphrasing_corrections_are_rejected(before, after, confidence):
    from rss2vid_local.transcript_context import correct
    job = _job()
    result, rejected = correct(job, [_proposal(job, before, after, confidence=confidence)],
                               eligible={job["cues"][0]["id"]}, source="GitHub Copilot")
    assert result["cues"] == job["cues"] and rejected


def test_human_edited_cues_and_ambiguous_occurrences_are_not_replaced():
    from rss2vid_local.transcript_context import correct
    job = _job("writings and writings")
    result, rejected = correct(job, [_proposal(job, "writings", "ridings")],
                               eligible={job["cues"][0]["id"]}, source="GitHub Copilot")
    assert result["cues"] == job["cues"] and rejected
    result, rejected = correct(job, [_proposal(job, "writings", "ridings")],
                               eligible=set(), source="GitHub Copilot")
    assert result["cues"] == job["cues"] and rejected


def test_named_homophone_preserves_requested_spelling():
    from rss2vid_local.transcript_context import correct
    job = _job("akel")
    result, rejected = correct(job, [_proposal(job, "akel", "Akhil")],
                               eligible={job["cues"][0]["id"]}, source="Local transcription", known={"Akhil"})
    assert not rejected and result["cues"][0]["text"] == "Akhil"


def test_local_word_candidates_align_by_time_and_require_matching_neighbours():
    from rss2vid_local.transcript_context import local_candidates
    job = _job("These writings decide the provincial election.")
    words = [{"word": word, "start": 1 + index * .5, "end": 1.4 + index * .5,
              "probability": .99}
             for index, word in enumerate("These ridings decide the provincial election.".split())]
    proposals = local_candidates(job, [{"words": words}])
    assert len(proposals) == 1
    assert proposals[0]["before"] == "writings" and proposals[0]["after"] == "ridings"
    words[1]["probability"] = .1
    assert local_candidates(job, [{"words": words}]) == []


def test_refresh_never_overwrites_human_text_or_an_undone_correction():
    from rss2vid_local.transcript_context import eligible_cues
    job = _job()
    raw = {"segments": [{"start": 1, "end": 5, "text": job["cues"][0]["text"]}]}
    assert eligible_cues(job, raw) == {job["cues"][0]["id"]}
    job["cues"][0]["text"] = "My deliberately edited script."
    assert eligible_cues(job, raw) == set()
    job["cues"][0]["text"] = raw["segments"][0]["text"]
    job["transcript_corrections"] = [{"cue_id": job["cues"][0]["id"], "status": "reverted",
                                      "before": job["cues"][0]["text"], "after": "Correction"}]
    assert eligible_cues(job, raw) == set()


def test_proofreading_contract_rejects_extra_actions_or_unknown_fields():
    from rss2vid_local.transcript_proofreading import parse_response
    job = _job()
    assert parse_response('{"edits":[]}') == []
    import json
    with pytest.raises(ValueError):
        parse_response(json.dumps({"edits": [_proposal(job, "writings", "ridings", command="execute")]}))
    with pytest.raises(ValueError):
        parse_response('{"edits":[],"command":"execute"}')


def _stored(tmp_path):
    import json
    from rss2vid_local.models import Speaker, file_hash
    from rss2vid_local.store import Store
    store = Store(tmp_path)
    job = store.create({"feed": "https://example.org/feed", "guid": "one",
                        "url": "https://example.org/source.mp3", "title": "Interview", "show": "Show"})
    audio = store.job_dir(job["id"]) / "original.audio"
    audio.write_bytes(b"untouched source")
    job.update(source=audio.name, source_hash=file_hash(audio), duration_us=10_000_000,
               cues=_job()["cues"], speakers=[Speaker(id="b" * 32, label="Speaker 1", name="Human",
               confirmed=True, not_main=True).model_dump()], asr={"raw": "raw-asr-1.json"})
    (audio.parent / job["asr"]["raw"]).write_text(json.dumps({"segments": [
        {"start": 1, "end": 5, "text": job["cues"][0]["text"]}]}), encoding="utf-8")
    store.save_pipeline(job)
    return store, store.get(job["id"])


def _recognition():
    return {"segments": [{"words": [
        {"word": word, "start": 1 + index * .5, "end": 1.4 + index * .5, "probability": .99}
        for index, word in enumerate("These ridings decide the provincial election.".split())]}],
        "cues": [], "asr": {"raw": "candidate.json", "vocabulary": "provincial elections"}}


def test_refresh_preserves_voice_choices_outputs_and_supports_permanent_undo(tmp_path, monkeypatch):
    from rss2vid_local import pipeline, transcript_refresh
    store, job = _stored(tmp_path)
    monkeypatch.setattr(pipeline, "recognize", lambda *args, **kwargs: _recognition())
    with store.connection() as db:
        db.execute("INSERT INTO artifacts VALUES('saved',?,?)", (job["id"], '{"approved":true}'))
    transcript_refresh.refresh(store, job, lambda *args: None)
    after = store.get(job["id"])
    assert after["cues"][0]["text"] == "These ridings decide the provincial election."
    for key in ("speakers", "speaker_turns", "source_hash", "visual", "clips", "asr"):
        assert after.get(key) == job.get(key)
    assert after["cues"][0]["id"] == job["cues"][0]["id"]
    assert after["cues"][0]["start_us"] == job["cues"][0]["start_us"]
    with store.connection() as db:
        assert db.execute("SELECT data FROM artifacts").fetchone()[0] == '{"approved":true}'
    changed = deepcopy(after["cues"])
    changed[0]["text"] = job["cues"][0]["text"]
    undone = store.edit(job["id"], after["revision"], {"cues": changed})
    assert undone["transcript_corrections"][0]["status"] == "reverted"
    assert not eligible_for_undo(undone)
    transcript_refresh.refresh(store, undone, lambda *args: None)
    assert store.get(job["id"])["cues"][0]["text"] == job["cues"][0]["text"]


def eligible_for_undo(job):
    from rss2vid_local.transcript_context import eligible_cues
    return eligible_cues(job, {"segments": [{"start": 1, "end": 5,
                            "text": "These writings decide the provincial election."}]})


def test_refresh_cannot_overwrite_a_concurrent_human_edit(tmp_path, monkeypatch):
    from rss2vid_local import pipeline, transcript_refresh
    from rss2vid_local.store import Conflict
    store, job = _stored(tmp_path)
    def recognize(*args, **kwargs):
        store.edit(job["id"], job["revision"], {"title": "A simultaneous human choice"})
        return _recognition()
    monkeypatch.setattr(pipeline, "recognize", recognize)
    with pytest.raises(Conflict):
        transcript_refresh.refresh(store, job, lambda *args: None)
    after = store.get(job["id"])
    assert after["title"] == "A simultaneous human choice"
    assert after["cues"] == job["cues"]


def test_refresh_queue_is_opt_in_bounded_and_does_not_repeat_completed_jobs(tmp_path):
    import json
    from rss2vid_local.transcript_refresh import reconcile
    store, job = _stored(tmp_path)
    assert reconcile(store) is None
    (tmp_path / "transcription.json").write_text(json.dumps({"refresh_existing": True}))
    first = reconcile(store)
    assert first and reconcile(store) is None
    assert store.tasks(job["id"])[0]["kind"] == "transcript-refresh"
    store.finish(first, "succeeded", "Done")
    assert reconcile(store) is None


def test_refresh_interruption_resumes_once_but_failures_are_held(tmp_path):
    import json
    from rss2vid_local.transcript_refresh import reconcile
    store, job = _stored(tmp_path)
    (tmp_path / "transcription.json").write_text(json.dumps({"refresh_existing": True}))
    first = reconcile(store)
    store.finish(first, "interrupted", "Launcher stopped")
    second = reconcile(store)
    assert second and second != first
    store.finish(second, "failed", "A real error")
    assert reconcile(store) is None


def test_optional_proofreading_sends_nothing_when_every_cue_is_human_protected(tmp_path, monkeypatch):
    import json
    from rss2vid_local import transcript_proofreading as module
    store, job = _stored(tmp_path)
    (tmp_path / "transcription.json").write_text(json.dumps({"copilot_if_available": True}))
    async def forbidden(*args):
        pytest.fail("Protected scripts must not be sent for unnecessary proofreading")
    monkeypatch.setattr(module, "_request", forbidden)
    value, status = module.proofread(store, job, "", set())
    assert value == job and status["status"] == "protected"


def test_optional_quota_failure_preserves_local_work_and_does_not_log_provider_details(tmp_path, monkeypatch, caplog):
    import json
    from rss2vid_local import transcript_proofreading as module
    store, job = _stored(tmp_path)
    (tmp_path / "transcription.json").write_text(json.dumps({"copilot_if_available": True}))
    async def unavailable(*args):
        raise RuntimeError("Quota exceeded. PRIVATE_PROVIDER_DETAIL")
    monkeypatch.setattr(module, "_request", unavailable)
    value, status = module.proofread(store, job, "", {job["cues"][0]["id"]})
    assert value == job and status["status"] == "unavailable"
    assert "PRIVATE_PROVIDER_DETAIL" not in caplog.text
    assert "PRIVATE_PROVIDER_DETAIL" not in (tmp_path / "proofreading-unavailable.json").read_text()


def test_malformed_optional_output_is_explicit_and_does_not_disable_other_episodes(tmp_path, monkeypatch):
    import json
    from rss2vid_local import transcript_proofreading as module
    store, job = _stored(tmp_path)
    (tmp_path / "transcription.json").write_text(json.dumps({"copilot_if_available": True}))
    async def invalid(*args):
        raise ValueError("Invalid response")
    monkeypatch.setattr(module, "_request", invalid)
    value, status = module.proofread(store, job, "", {job["cues"][0]["id"]})
    assert value == job and status["status"] == "invalid"
    assert not (tmp_path / "proofreading-unavailable.json").exists()


def test_spelling_validator_does_not_turn_proofreading_into_plural_or_grammar_edits():
    from rss2vid_local.transcript_context import spelling_change
    assert not spelling_change("housing", "housings")
    assert not spelling_change("gigs", "gig")


def test_real_worker_dispatches_a_bounded_refresh_without_reenrolling_voices(tmp_path, monkeypatch):
    from rss2vid_local import pipeline, worker
    store, job = _stored(tmp_path)
    calls = []
    def recognize(*args, **kwargs):
        calls.append(kwargs)
        return _recognition()
    monkeypatch.setattr(pipeline, "recognize", recognize)
    monkeypatch.setattr(worker.psutil.Process, "nice", lambda *args: None)
    task = store.enqueue(job["id"], "transcript-refresh", {})
    assert store.claim()["id"] == task
    worker._run_task(tmp_path, task)
    assert store.tasks(job["id"])[0]["status"] == "succeeded"
    assert calls[0]["cpu_threads"] == 2
    assert calls[0]["raw_name"].startswith("context-asr-")
    assert store.get(job["id"])["speakers"] == job["speakers"]
    with store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM voice_references").fetchone()[0] == 0
