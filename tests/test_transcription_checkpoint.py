import json
import sys
from dataclasses import make_dataclass
from types import SimpleNamespace

import pytest

from rss2vid_local import pipeline
from rss2vid_local.models import file_hash
from rss2vid_local.store import Store


@pytest.fixture
def recognition(tmp_path, monkeypatch):
    store = Store(tmp_path)
    job = store.create({"feed":"https://example.org/feed","url":"episode","title":"Test"})
    source = store.job_dir(job["id"])/"source.mp3"
    source.write_bytes(b"fixture original speech")
    job.update(source=source.name,source_hash=file_hash(source),duration_us=90_000_000,language="en")
    store.save_pipeline(job)
    model = tmp_path/"model"
    model.mkdir()
    (model/"model.bin").write_bytes(b"fixture model")
    (tmp_path/"model.json").write_text(json.dumps({
        "revision":"fixture-model","path":str(model),"hashes":{"model.bin":file_hash(model/"model.bin")}}))
    calls,commands = [],[]
    Word = make_dataclass("Word",["start","end","word","probability"])
    Segment = make_dataclass("Segment",["id","seek","start","end","text","words"])
    def segments():
        if len(calls)==1:
            yield Segment(0,0,0,35,"First words.",[Word(1,2,"First",.99)])
            yield Segment(1,3500,35,70,"Next words.",[Word(36,37,"Next",.99)])
            raise InterruptedError("Fixture restart")
        yield Segment(0,0,0,20,"Last words.",[Word(1,2,"Last",.99)])
    class Model:
        def __init__(self,*args,**kwargs):
            assert kwargs["cpu_threads"] == 2 and kwargs["local_files_only"]
        def transcribe(self,path,**kwargs):
            calls.append(kwargs)
            return segments(),SimpleNamespace(language="en")
    monkeypatch.setitem(sys.modules,"faster_whisper",SimpleNamespace(WhisperModel=Model))
    monkeypatch.setattr("rss2vid_local.transcript_context.model_vocabulary",lambda path,hints:hints)
    monkeypatch.setattr("rss2vid_local.media.command",lambda args,**kw:commands.append(args))
    return store,job,calls,commands


def run(recognition, **kwargs):
    store,job,_,_ = recognition
    return pipeline.recognize(store,job,lambda *args:None,cpu_threads=2,**kwargs)


def test_restart_reuses_completed_segments_and_restores_source_word_timing(recognition):
    store,job,calls,commands = recognition
    with pytest.raises(InterruptedError):
        run(recognition,raw_name="first.json")
    result = run(recognition,raw_name="resumed.json")
    assert len(calls)==2
    assert "-ss" in commands[1] and float(commands[1][commands[1].index("-ss")+1]) == 70
    assert [segment["text"] for segment in result["segments"]] == ["First words.","Next words.","Last words."]
    assert result["segments"][-1]["start"] == 70 and result["segments"][-1]["end"] == 90
    assert result["segments"][-1]["words"][0]["start"] == 71
    assert [cue["start_us"] for cue in result["cues"]] == [0,35_000_000,70_000_000]
    assert [cue["end_us"] for cue in result["cues"]] == [35_000_000,70_000_000,90_000_000]
    assert store.get(job["id"])["cues"] == []  # Recognition never replaces human decisions.
    again = run(recognition,raw_name="after-restart.json")
    assert again["segments"] == result["segments"] and again["cues"] == result["cues"]
    assert len(calls)==2 and len(commands)==2


@pytest.mark.parametrize("change",["language","vocabulary","source","model"])
def test_changed_recognition_context_cannot_reuse_old_words(recognition, change):
    store,job,calls,commands = recognition
    with pytest.raises(InterruptedError):
        run(recognition)
    if change == "language":
        job["language"] = "fr"
    elif change == "vocabulary":
        job["title"] = "Indigenous languages"
    elif change == "model":
        manifest = store.root/"model.json"
        info = json.loads(manifest.read_text())
        binary = store.root/"model"/"model.bin"
        binary.write_bytes(b"updated fixture model")
        info["hashes"]["model.bin"] = file_hash(binary)
        manifest.write_text(json.dumps(info))
    else:
        job["source_hash"] = "different-source"
    result = run(recognition)
    assert len(calls)==2 and "-ss" not in commands[-1]
    assert [segment["text"] for segment in result["segments"]] == ["Last words."]
    assert result["cues"][0]["start_us"] == 0


def test_corrupt_checkpoint_is_an_explicit_failure_not_silent_missing_speech(recognition):
    store,job,calls,_ = recognition
    with pytest.raises(InterruptedError):
        run(recognition)
    checkpoint = store.job_dir(job["id"])/"asr-checkpoint.json"
    value = json.loads(checkpoint.read_text(encoding="utf-8"))
    value["segments"][0]["text"] = "Corrupt saved words"
    checkpoint.write_text(json.dumps(value),encoding="utf-8")
    with pytest.raises(ValueError,match="checkpoint"):
        run(recognition)
    assert len(calls)==1


def test_restart_after_the_last_checkpoint_does_not_decode_an_empty_audio_tail(recognition):
    _,job,calls,commands = recognition
    job["duration_us"] = 70_000_000
    with pytest.raises(InterruptedError):
        run(recognition)
    result = run(recognition)
    assert len(calls)==1 and len(commands)==1
    assert len(result["cues"])==2 and result["cues"][-1]["end_us"]==70_000_000
