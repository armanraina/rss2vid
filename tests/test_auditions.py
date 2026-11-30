import io
import subprocess
import wave
from types import SimpleNamespace

import pytest

from rss2vid_local import auditions
from rss2vid_local.models import file_hash


@pytest.fixture
def source(tmp_path,monkeypatch):
    path=tmp_path/"source.mp3";path.write_bytes(b"synthetic encoded input stand-in")
    job={"source":path.name,"source_hash":file_hash(path),"duration_us":4_000_000_000}
    auditions.encoded_sample.cache_clear()
    monkeypatch.setattr(auditions,"executable",lambda _: "ffmpeg")
    yield job,tmp_path,path
    auditions.encoded_sample.cache_clear()


@pytest.mark.parametrize(("start","end"),[(-1,1),(1,1),(0,30_000_001),(0,4_000_000_001)])
def test_audition_refuses_invalid_windows_before_starting_decoder(source,monkeypatch,start,end):
    def unexpected(*_,**__):pytest.fail("Invalid excerpt launched a decoder")
    monkeypatch.setattr(auditions.subprocess,"run",unexpected)
    with pytest.raises(ValueError,match="inside this episode"):
        auditions.audition(source[0],source[1],start,end)


def test_audition_caches_bounded_transport_but_rechecks_source_before_cache_hit(source,monkeypatch):
    calls=[]
    def decode(args,**options):
        calls.append((args,options))
        return SimpleNamespace(returncode=0,stdout=b"\0\0"*32_000,stderr=b"")
    monkeypatch.setattr(auditions.subprocess,"run",decode)
    job,directory,path=source
    data=auditions.audition(job,directory,3_500_000_000,3_502_000_000)
    assert auditions.audition(job,directory,3_500_000_000,3_502_000_000)==data
    assert len(calls)==1
    args,options=calls[0]
    assert args[args.index("-ss")+1]=="3500.000000"
    assert args[args.index("-t")+1]=="2.000000"
    assert args[args.index("-protocol_whitelist")+1]=="file,pipe"
    assert options["timeout"]==30
    with wave.open(io.BytesIO(data)) as audio:
        assert (audio.getnchannels(),audio.getframerate(),audio.getnframes())==(1,16000,32000)
    path.write_bytes(b"changed source")
    with pytest.raises(ValueError,match="missing or changed"):
        auditions.audition(job,directory,3_500_000_000,3_502_000_000)
    assert len(calls)==1


@pytest.mark.parametrize("failure",["timeout","decoder","empty","changed"])
def test_audition_failures_are_actionable_and_never_cached(source,monkeypatch,failure):
    job,directory,path=source
    def decode(*args,**_):
        if failure=="timeout":raise subprocess.TimeoutExpired(args[0],30)
        if failure=="changed":path.write_bytes(b"changed during decode")
        return SimpleNamespace(returncode=1 if failure=="decoder" else 0,
            stdout=b"" if failure=="empty" else b"\0\0"*16000,stderr=b"fixture decoder error")
    monkeypatch.setattr(auditions.subprocess,"run",decode)
    with pytest.raises(ValueError,match={
        "timeout":"exceeded 30 seconds","decoder":"fixture decoder error",
        "empty":"No audio","changed":"changed during sample"}[failure]):
        auditions.audition(job,directory,0,1_000_000)
    assert auditions.encoded_sample.cache_info().currsize==0
