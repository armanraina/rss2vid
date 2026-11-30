import copy

import pytest

from rss2vid_local import media


def valid_probe():
    return {"duration_us":2_000_000,"streams":[
        {"codec_type":"video","width":1080,"height":1920,"codec_name":"h264",
         "pix_fmt":"yuv420p","r_frame_rate":"30/1","duration":"2.0","start_time":"0"},
        {"codec_type":"audio","codec_name":"aac","sample_rate":"48000","duration":"2.0","start_time":"0"}]}


def test_render_contract_accepts_frame_and_aac_padding_without_hiding_drift():
    info=valid_probe()
    info["duration_us"]+=round((1/30+1024/48000)*1e6)-1
    info["streams"][0]["duration"]="2.033333"
    media.validate_rendered_streams(info,1080,1920,2)
    info["duration_us"]+=2
    with pytest.raises(ValueError,match="frame/AAC"):
        media.validate_rendered_streams(info,1080,1920,2)


@pytest.mark.parametrize(("stream","field","value","message"),[
    (0,"width",1920,"profile"),(0,"pix_fmt","yuv444p","profile"),
    (0,"r_frame_rate","24/1","profile"),(1,"sample_rate","44100","profile"),
    (1,"duration","1.8","duration drift"),(1,"start_time","0.2","start-time drift"),
    (0,"duration","nan","invalid"),(1,"start_time","inf","invalid")])
def test_render_contract_rejects_wrong_format_and_audio_timing(stream,field,value,message):
    info=copy.deepcopy(valid_probe());info["streams"][stream][field]=value
    with pytest.raises(ValueError,match=message):
        media.validate_rendered_streams(info,1080,1920,2)


def test_render_contract_reports_missing_audio_explicitly():
    info=valid_probe();info["streams"].pop()
    with pytest.raises(ValueError,match="audio and video"):
        media.validate_rendered_streams(info,1080,1920,2)
