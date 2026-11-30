import copy

import pytest

from rss2vid_local import profiles
from rss2vid_local.models import file_hash
from rss2vid_local.store import Store
from test_profiles import job, picture, FEED


def test_automatic_icon_uses_consent_and_show_cache_without_changing_accent(tmp_path,monkeypatch):
    store = Store(tmp_path)
    value = job(store)
    value["episode"]["artwork"] = "https://example.org/channel.png"
    calls = []
    def download(url,target,*args,**kwargs):
        calls.append(url)
        target.write_bytes(picture())
    monkeypatch.setattr("rss2vid_local.intake.stream_download",download)
    assert not profiles.prepare_feed_icon(store,copy.deepcopy(value))["brand"]["logo"]
    assert calls == []
    profiles.confirm_rights(store,FEED)
    prepared = profiles.prepare_feed_icon(store,copy.deepcopy(value))
    assert prepared["brand"]["logo"]
    assert prepared["brand"]["accent"] == value["brand"]["accent"]
    assert file_hash(store.job_dir(value["id"])/"assets"/prepared["brand"]["logo"])+".png" == prepared["brand"]["logo"]
    cached = job(Store(tmp_path),"cached")
    cached["episode"]["artwork"] = value["episode"]["artwork"]
    assert profiles.prepare_feed_icon(store,cached)["brand"]["logo"] == prepared["brand"]["logo"]
    assert len(calls) == 1
    profiles.remember_branding(store,prepared)
    next_job = job(store,"two")
    assert next_job["brand"]["logo"] == prepared["brand"]["logo"]
    assert profiles.prepare_feed_icon(store,next_job)["brand"]["logo"] == prepared["brand"]["logo"]
    assert len(calls) == 1
    no_icon = {**prepared,"icon_mode":"none","brand":{**prepared["brand"],"logo":""}}
    profiles.remember_branding(store,no_icon)
    assert not profiles.prepare_feed_icon(store,job(store,"three"))["brand"]["logo"]
    assert len(calls) == 1


@pytest.mark.parametrize("mode,scope",[("custom","show"),("none","show"),("auto","episode")])
def test_explicit_icon_and_episode_overrides_never_fetch(mode,scope,tmp_path,monkeypatch):
    store = Store(tmp_path)
    value = job(store)
    value.update(icon_mode=mode,show_branding=scope)
    value["episode"]["artwork"]="https://example.org/icon.png"
    profiles.confirm_rights(store,FEED)
    monkeypatch.setattr("rss2vid_local.intake.stream_download",
                        lambda *a,**k:pytest.fail("Explicit icon override must not fetch"))
    assert profiles.prepare_feed_icon(store,value) == value


def test_bad_or_missing_icon_is_an_explicit_nonblocking_notice(tmp_path,monkeypatch):
    store = Store(tmp_path)
    value = job(store)
    profiles.confirm_rights(store,FEED)
    missing = profiles.prepare_feed_icon(store,copy.deepcopy(value))
    assert not missing["brand"]["logo"] and missing["icon_notice"]
    value["episode"]["artwork"]="https://example.org/bad.png"
    monkeypatch.setattr("rss2vid_local.intake.stream_download",
                        lambda url,target,*a,**k:target.write_bytes(b"not an image"))
    invalid = profiles.prepare_feed_icon(store,value)
    assert not invalid["brand"]["logo"] and "unavailable" in invalid["icon_notice"].lower()


def test_icon_api_keeps_removal_and_custom_choices_and_can_restore_rss(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from test_profiles import create_profile_app
    app = create_profile_app(tmp_path)
    store = app.state.store
    value = job(store)
    value["episode"]["artwork"] = "https://example.org/channel.png"
    store.save_pipeline(value)
    profiles.confirm_rights(store,FEED)
    monkeypatch.setattr("rss2vid_local.intake.stream_download",
                        lambda url,target,*a,**k:target.write_bytes(picture()))
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"}) as client:
        url = f"/api/jobs/{value['id']}"
        response = client.post(url+"/feed-icon",json={"revision":0})
        assert response.status_code == 200,response.text
        selected = response.json()
        assert selected["brand"]["logo"] and selected["icon_mode"] == "auto"
        removed = client.patch(url,json={"revision":selected["revision"],"icon_mode":"none",
                                         "brand":{**selected["brand"],"logo":""}}).json()
        assert removed["icon_mode"] == "none"
        assert job(Store(tmp_path),"later")["icon_mode"] == "none"
        assert client.post(url+"/feed-icon",json={"revision":0}).status_code == 409
        restored = client.post(url+"/feed-icon",json={"revision":removed["revision"]}).json()
        assert restored["brand"]["logo"] == selected["brand"]["logo"] and restored["icon_mode"] == "auto"
        custom = client.patch(url,json={"revision":restored["revision"],"icon_mode":"custom",
                                        "brand":restored["brand"]}).json()
        assert custom["icon_mode"] == "custom"


def test_automatic_icon_cache_resolution_does_not_change_pinned_show_choices(tmp_path,monkeypatch):
    store = Store(tmp_path)
    value = job(store)
    profiles.confirm_rights(store,FEED)
    profiles.remember_branding(store,value)
    revision = profiles.get_show_profile(store,FEED)["revision"]
    value["episode"]["artwork"] = "https://example.org/channel.png"
    monkeypatch.setattr("rss2vid_local.intake.stream_download",
                        lambda url,target,*a,**k:target.write_bytes(picture()))
    prepared = profiles.prepare_feed_icon(store,value)
    profiles.remember_branding(store,prepared)
    assert profiles.get_show_profile(Store(tmp_path),FEED)["revision"] == revision
    assert job(store,"daily-next")["brand"]["logo"] == prepared["brand"]["logo"]


@pytest.mark.parametrize("artwork_result",["available","missing","unavailable","feed_unavailable"])
def test_legacy_icon_api_uses_real_feed_loader_and_preserves_overrides(tmp_path,monkeypatch,artwork_result):
    from fastapi.testclient import TestClient
    from test_profiles import create_profile_app
    from rss2vid_local.intake import FEED_LIMIT
    from rss2vid_local.models import Visual
    app = create_profile_app(tmp_path)
    store = app.state.store
    value = job(store)
    value.update(show_branding="episode",audio_mode="original")
    value["brand"].update(show="Episode branding override",accent="#83e6c2")
    value["visual"] = Visual(preset="margin_notes").model_dump()
    store.save_pipeline(value)
    profiles.confirm_rights(store,FEED)
    profile = profiles.get_show_profile(store,FEED)
    artwork = "https://example.org/channel.png"
    image = "" if artwork_result == "missing" else f'<image><url>{artwork}</url></image>'
    feed = (f'<rss version="2.0"><channel><title>Changed feed title</title>{image}'
            '<item><title>Another episode</title><guid>other</guid>'
            '<enclosure url="https://example.org/other.mp3" type="audio/mpeg"/>'
            '</item></channel></rss>').encode()
    calls = []
    def download(url,target,limit,deadline,progress=None):
        calls.append(url)
        if url == FEED:
            assert target.parent == store.root and (limit,deadline) == (FEED_LIMIT,300)
            if artwork_result == "feed_unavailable":
                raise ValueError("Download failed: HTTP 503")
            target.write_bytes(feed)
        else:
            assert url == artwork and (limit,deadline) == (10*1024*1024,60)
            if artwork_result == "unavailable":
                raise ValueError("Download failed: HTTP 404")
            target.write_bytes(picture())
    monkeypatch.setattr("rss2vid_local.intake.stream_download",download)
    assert not profiles.prepare_feed_icon(store,value)["brand"]["logo"]
    assert not calls
    with TestClient(app,base_url="http://127.0.0.1:8765",
                    headers={"Origin":"http://127.0.0.1:8765"},
                    raise_server_exceptions=False) as client:
        response = client.post(f"/api/jobs/{value['id']}/feed-icon",json={"revision":value["revision"]})
    assert response.status_code == 200,response.text
    selected = response.json()
    assert selected["icon_mode"] == "auto"
    assert {**selected["brand"],"logo":""} == value["brand"]
    for key in ("visual","audio_mode","show_branding","speakers","speaker_turns","cues"):
        assert selected[key] == value[key]
        assert store.get(value["id"])[key] == value[key]
    for result in (selected,store.get(value["id"])):
        assert {k:v for k,v in result["episode"].items() if k!="metadata_notice"} == value["episode"]
    import json
    with store.connection() as db:
        assert json.loads(db.execute("SELECT data FROM jobs WHERE id=?",(value["id"],)).fetchone()[0])["episode"] == value["episode"]
    if artwork_result == "available":
        assert selected["brand"]["logo"] and not selected["icon_notice"]
        assert (store.job_dir(value["id"])/"assets"/selected["brand"]["logo"]).is_file()
    else:
        assert not selected["brand"]["logo"] and selected["icon_notice"]
    assert store.get(value["id"])["brand"] == selected["brand"]
    assert profiles.get_show_profile(store,FEED) == profile
    assert calls == ([FEED] if artwork_result in ("missing","feed_unavailable") else [FEED,artwork])
    assert not list(store.root.glob("feed-*.xml"))
    assert not list(profiles.profile_dir(store,FEED).glob("feed-icon-*.partial"))
