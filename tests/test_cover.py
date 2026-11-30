import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from rss2vid_local import api


def distinctive_cover():
    image=Image.new("RGB",(120,120),"#162d59")
    draw=ImageDraw.Draw(image)
    draw.rectangle((60,0,119,79),fill="#f4b942")
    draw.rectangle((60,80,119,119),fill="#fff8e9")
    output=io.BytesIO();image.save(output,format="PNG")
    return output.getvalue()


@pytest.fixture
def client(tmp_path):
    with TestClient(api.create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as value:
        value.headers.update({"Origin":"http://127.0.0.1:8765"})
        yield value


def create_job(client,artwork="https://example.org/cover.png"):
    return client.app.state.store.create({"feed":"https://example.org/feed.xml",
        "url":"https://example.org/audio.mp3","title":"Cover fixture","artwork":artwork})


def test_cover_suggestions_use_bounded_download_and_cache_without_editing_job(client,monkeypatch):
    job=create_job(client);store=client.app.state.store;calls=[]
    def download(url,destination,limit,deadline):
        calls.append((url,limit,deadline));destination.write_bytes(distinctive_cover())
    monkeypatch.setattr(api,"stream_download",download)
    url=f"/api/jobs/{job['id']}/cover-colors"
    assert client.get(url).status_code==200
    response=client.post(url)
    assert response.status_code==200
    result=response.json()
    assert set(result["colors"])=={"#162d59","#f4b942","#fff8e9"}
    assert result["image"].startswith("data:image/png;base64,")
    assert calls==[("https://example.org/cover.png",10*1024*1024,60)]
    assert client.get(url).json()==result
    assert store.get(job["id"])==job
    assert store.tasks(job["id"])==[]
    assert not list(store.job_dir(job["id"]).glob("*.partial"))


def test_cover_cache_is_not_a_render_input_but_selected_accent_is(client,monkeypatch):
    from rss2vid_local.pipeline import snapshot,render_key
    job=create_job(client);store=client.app.state.store
    job.update(source_hash="f"*64,duration_us=2_000_000)
    store.save_pipeline(job)
    before=render_key(snapshot(job,"episode",False))
    monkeypatch.setattr(api,"stream_download",lambda url,path,*_:path.write_bytes(distinctive_cover()))
    assert client.post(f"/api/jobs/{job['id']}/cover-colors").status_code==200
    assert render_key(snapshot(store.get(job["id"]),"episode",False))==before
    brand={**job["brand"],"accent":"#f4b942"}
    response=client.patch(f"/api/jobs/{job['id']}",json={"revision":job["revision"],"brand":brand})
    assert response.status_code==200
    changed=store.get(job["id"])
    assert changed["revision"]==job["revision"]+1
    assert changed["source_hash"]==job["source_hash"]
    assert changed["cues"]==job["cues"]
    assert render_key(snapshot(changed,"episode",False))!=before


def test_older_job_resolves_show_cover_only_on_explicit_request(client,monkeypatch):
    job=create_job(client,"");calls=[]
    monkeypatch.setattr(api,"load_feed",lambda url,root:
        calls.append(url) or {"artwork":"https://example.org/old-cover.png"})
    monkeypatch.setattr(api,"stream_download",lambda url,path,*_:
        path.write_bytes(distinctive_cover()))
    url=f"/api/jobs/{job['id']}/cover-colors"
    assert client.get(url).status_code==200
    assert calls==[]
    assert client.post(url).status_code==200
    assert calls==[job["episode"]["feed"]]
    assert client.app.state.store.get(job["id"])==job


def test_missing_or_unreadable_cover_leaves_manual_job_untouched(client,monkeypatch):
    job=create_job(client,"");url=f"/api/jobs/{job['id']}/cover-colors"
    monkeypatch.setattr(api,"load_feed",lambda *_:{"artwork":""})
    response=client.post(url)
    assert response.status_code==200
    assert response.json()["colors"]==[]
    assert "manual" in response.json()["message"].lower()
    monkeypatch.setattr(api,"load_feed",lambda *_:{"artwork":"https://example.org/broken.png"})
    monkeypatch.setattr(api,"stream_download",lambda url,path,*_:path.write_bytes(b"not an image"))
    response=client.post(url)
    assert response.status_code==400
    assert "cover" in response.json()["detail"].lower()
    assert client.app.state.store.get(job["id"])==job


def test_cover_cache_permission_failure_is_actionable_without_editing_job(client,monkeypatch):
    from rss2vid_local import cover
    job=create_job(client)
    monkeypatch.setattr(api,"stream_download",lambda url,path,*_:path.write_bytes(distinctive_cover()))
    def denied(*_):raise PermissionError("fixture write denied")
    monkeypatch.setattr(cover,"save_cover",denied)
    response=client.post(f"/api/jobs/{job['id']}/cover-colors")
    assert response.status_code==400
    assert "permissions" in response.json()["detail"]
    assert client.app.state.store.get(job["id"])==job
    assert not list(client.app.state.store.job_dir(job["id"]).glob("*.partial"))


def test_monochrome_and_transparency_do_not_invent_colors():
    from rss2vid_local.cover import cover_image, palette
    image=Image.new("RGBA",(20,20),(222,0,222,0))
    ImageDraw.Draw(image).rectangle((5,5,15,15),fill="#444444")
    output=io.BytesIO();image.save(output,format="PNG")
    assert palette(cover_image(output.getvalue()))==["#444444"]


def test_cover_pixel_limit_and_corrupt_cache_are_explicit(tmp_path):
    from rss2vid_local.cover import cover_image, save_cover, cached_cover
    image=Image.new("1",(4001,4000));output=io.BytesIO();image.save(output,format="PNG")
    with pytest.raises(ValueError,match="16 megapixels"):
        cover_image(output.getvalue())
    save_cover(tmp_path,distinctive_cover())
    next(tmp_path.glob("cover-*.png")).write_bytes(b"changed")
    with pytest.raises(ValueError,match="cached|Cached"):
        cached_cover(tmp_path)
