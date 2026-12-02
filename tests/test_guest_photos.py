import copy
import pytest
from fastapi.testclient import TestClient

from rss2vid_local.api import create_app
from rss2vid_local.profiles import get_show_profile
from rss2vid_local.store import Store
from test_guest_review import prepared
from test_profiles import picture

ORIGIN = "http://127.0.0.1:8765"
IMAGE = "https://upload.wikimedia.org/wikipedia/commons/a/ab/Christine_Boyle.jpg"
SOURCE = "https://commons.wikimedia.org/wiki/File:Christine_Boyle.jpg"
LICENSE = "https://creativecommons.org/licenses/by/2.0/"


def commons_page(**values):
    info = {"mime":"image/jpeg","url":IMAGE,"thumburl":IMAGE,"descriptionurl":SOURCE,
            "extmetadata":{"Artist":{"value":"<a href='https://example.org'>BC NDP</a>"},
                           "LicenseShortName":{"value":"CC BY 2.0"},
                           "LicenseUrl":{"value":LICENSE}}}
    info.update(values)
    return {"title":"File:Christine Boyle.jpg","imageinfo":[info]}


def test_commons_candidates_keep_only_vetted_licensed_bitmaps_and_strip_metadata_markup():
    from rss2vid_local.guest_photos import commons_candidates
    valid = commons_page()
    pdf = commons_page(mime="application/pdf")
    other_host = commons_page(thumburl="https://example.org/unknown.jpg")
    missing_author = commons_page()
    missing_author["imageinfo"][0]["extmetadata"]["Artist"]["value"] = ""
    nonfree = commons_page()
    nonfree["imageinfo"][0]["extmetadata"]["LicenseUrl"]["value"] = "https://creativecommons.org/licenses/by-nc/4.0/"
    payload = {"query":{"pages":[pdf,other_host,missing_author,nonfree,valid,copy.deepcopy(valid)]}}
    result = commons_candidates(payload)
    assert len(result) == 1
    assert result[0]["author"] == "BC NDP"
    assert result[0]["source_url"] == SOURCE and result[0]["license_url"] == LICENSE
    assert result[0]["image_url"] == IMAGE and result[0]["kind"] == "commons"


@pytest.mark.parametrize("url", [
    "file:///C:/Users/private.jpg", "http://upload.wikimedia.org/picture.jpg",
    "https://upload.wikimedia.org@127.0.0.1/a.jpg",
    "https://upload.wikimedia.org.evil.example/a.jpg", "https://upload.wikimedia.org:8443/a.jpg",
])
def test_commons_never_returns_unsafe_candidate_urls(url):
    from rss2vid_local.guest_photos import commons_candidates
    assert commons_candidates({"query":{"pages":[commons_page(thumburl=url)]}}) == []


def test_lookup_is_cached_and_does_not_assign_identity_or_queue_work(tmp_path, monkeypatch):
    from rss2vid_local import guest_photos
    store = Store(tmp_path)
    value = prepared(store)
    calls = []
    def lookup(root, name):
        calls.append(name)
        return {"query":{"pages":[commons_page()]}}
    monkeypatch.setattr(guest_photos,"commons_lookup",lookup)
    before = store.get(value["id"])
    with TestClient(create_app(tmp_path,start_worker=False),base_url=ORIGIN) as client:
        params = {"name":"Christine Boyle","speaker_id":"a"*32}
        first = client.get(f"/api/jobs/{value['id']}/photos",params=params)
        assert first.status_code == 200,first.text
        assert len(first.json()["items"]) == 1
        again = client.get(f"/api/jobs/{value['id']}/photos",params=params)
        assert again.status_code == 200 and again.json()["items"] == first.json()["items"]
    assert calls == ["Christine Boyle"]
    assert store.get(value["id"]) == before and not store.tasks(value["id"])
    assert not get_show_profile(store,value["episode"]["feed"])["people"]


def test_photo_selection_requires_rights_revision_name_and_episode_then_preserves_credit(tmp_path, monkeypatch):
    from rss2vid_local import guest_photos
    from rss2vid_local.pipeline import snapshot
    store = Store(tmp_path)
    value,other = prepared(store,1),prepared(store,2)
    monkeypatch.setattr(guest_photos,"commons_lookup",lambda *args:{"query":{"pages":[commons_page()]}})
    downloaded = []
    def download(root, url):
        downloaded.append(url)
        return picture()
    monkeypatch.setattr(guest_photos,"download_image",download)
    with TestClient(create_app(tmp_path,start_worker=False),base_url=ORIGIN) as client:
        base = f"/api/jobs/{value['id']}/photos"
        candidate = client.get(base,params={"name":"Christine Boyle","speaker_id":"a"*32}).json()["items"][0]
        body = {"revision":value["revision"],"speaker_id":"a"*32,"name":"Christine Boyle",
                "candidate_id":candidate["id"],"rights_confirmed":True}
        for change in ({"rights_confirmed":False},{"name":"Someone Else"},{"revision":value["revision"]+1}):
            rejected = client.post(base+"/select",headers={"Origin":ORIGIN},json={**body,**change})
            assert rejected.status_code in (400,409),rejected.text
        cross = client.post(f"/api/jobs/{other['id']}/photos/select",
                            headers={"Origin":ORIGIN},json=body)
        assert cross.status_code in (400,409),cross.text
        assert not downloaded and not get_show_profile(store,value["episode"]["feed"])["people"]
        response = client.post(base+"/select",headers={"Origin":ORIGIN},json=body)
        assert response.status_code == 200,response.text
    saved = store.get(value["id"])
    group = saved["speakers"][0]
    assert group["name"] == "Christine Boyle" and group["portrait_confirmed"] and group["person_id"]
    person = get_show_profile(store,value["episode"]["feed"])["people"][0]
    assert person["photo_credit"]["author"] == "BC NDP"
    assert saved["asset_credits"][group["portrait"]]["source_url"] == SOURCE
    assert downloaded == [IMAGE]
    saved.update(source_hash="a"*64,visual={**saved["visual"],"preset":"studio_ring"})
    snap = snapshot(saved,"episode",False)
    assert snap["image_credits"][0]["license_url"] == LICENSE
    unused = copy.deepcopy(saved)
    unused["asset_credits"]["f"*64+".png"] = {**person["photo_credit"],"author":"Unused"}
    assert snapshot(unused,"episode",False) == snap


def test_photo_source_failure_is_explicit_but_does_not_change_jobs_or_people(tmp_path, monkeypatch):
    from rss2vid_local import guest_photos
    store = Store(tmp_path)
    value = prepared(store)
    def unavailable(*args):
        raise ValueError("Photo lookup failed: HTTP 503")
    monkeypatch.setattr(guest_photos,"commons_lookup",unavailable)
    before = store.get(value["id"])
    with TestClient(create_app(tmp_path,start_worker=False),base_url=ORIGIN) as client:
        response = client.get(f"/api/jobs/{value['id']}/photos",
                              params={"name":"Christine Boyle","speaker_id":"a"*32})
        assert response.status_code == 200,response.text
        assert "503" in response.json()["message"] and response.json()["items"] == []
    assert store.get(value["id"]) == before
    assert not get_show_profile(store,value["episode"]["feed"])["people"]


def test_episode_artwork_preview_is_pinned_download_not_browser_network_and_is_still_user_confirmed(tmp_path, monkeypatch):
    from rss2vid_local import guest_photos
    store = Store(tmp_path)
    value = prepared(store)
    value["episode"].update(item_artwork="https://example.org/guest.jpg",artwork="https://example.org/logo.jpg")
    store.save_pipeline(value)
    monkeypatch.setattr(guest_photos,"commons_lookup",lambda *args:{})
    downloads = []
    def download(root, url):
        downloads.append(url)
        return picture()
    monkeypatch.setattr(guest_photos,"download_image",download)
    result = guest_photos.suggest(store,value["id"],"Christine Boyle","a"*32)
    item, = result["items"]
    assert item["kind"] == "artwork" and item["license"] == "User-confirmed rights"
    assert item["thumbnail"].startswith(f"/api/jobs/{value['id']}/photos/")
    assert not downloads
    assert guest_photos.preview(store,value["id"],"Christine Boyle","a"*32,item["id"]).startswith(b"\x89PNG")
    assert downloads == ["https://example.org/guest.jpg"]
    assert not get_show_profile(store,value["episode"]["feed"])["people"]


def test_item_artwork_is_preserved_separately_from_channel_logo():
    from rss2vid_local.intake import parse_feed
    xml = b"""<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel><title>Show</title>
      <itunes:image href="https://example.org/logo.jpg"/>
      <item><title>Guest</title><itunes:image href="https://example.org/guest.jpg"/></item>
      </channel></rss>"""
    episode, = parse_feed(xml,"https://example.org/feed")["episodes"]
    assert episode["artwork"] == "https://example.org/logo.jpg"
    assert episode["item_artwork"] == "https://example.org/guest.jpg"


def test_shared_person_reuse_keeps_credit_after_removing_the_library_entry(tmp_path):
    from rss2vid_local.guest_photos import commons_candidates
    from rss2vid_local.photo_credits import PhotoCredit
    from rss2vid_local.profiles import add_person, assign_person, remove_person
    store = Store(tmp_path)
    one,two = prepared(store,1),prepared(store,2)
    candidate, = commons_candidates({"query":{"pages":[commons_page()]}})
    credit = {key:candidate[key] for key in PhotoCredit.model_fields}
    person = add_person(store,one["episode"]["feed"],"Christine Boyle",picture(),True,photo_credit=credit)
    for job in (one,two):
        assign_person(store,job["id"],job["revision"],"a"*32,person["id"])
        assert store.get(job["id"])["asset_credits"][person["portrait"]] == credit
    profile = get_show_profile(store,one["episode"]["feed"])
    remove_person(store,profile["feed"],profile["revision"],person["id"])
    assert store.get(two["id"])["asset_credits"][person["portrait"]] == credit


def test_commons_attribution_upgrades_permission_only_metadata_without_downgrading_it(tmp_path):
    from rss2vid_local.guest_photos import commons_candidates
    from rss2vid_local.photo_credits import PhotoCredit
    from rss2vid_local.profiles import add_person
    store = Store(tmp_path)
    job = prepared(store)
    permission = {"title":"Episode artwork","author":"","license":"User-confirmed rights",
                  "license_url":"","source_url":"https://example.org/guest.jpg"}
    before = add_person(store,job["episode"]["feed"],"Christine Boyle",picture(),True,photo_credit=permission)
    candidate, = commons_candidates({"query":{"pages":[commons_page()]}})
    credit = {key:candidate[key] for key in PhotoCredit.model_fields}
    after = add_person(store,job["episode"]["feed"],"Christine Boyle",picture(),True,photo_credit=credit)
    assert before["id"] == after["id"] and after["photo_credit"] == credit
    assert add_person(store,job["episode"]["feed"],"Christine Boyle",picture(),True,
                      photo_credit=permission)["photo_credit"] == credit


@pytest.mark.parametrize("payload", [
    [], {"query":{"pages":"invalid"}}, {"query":{"pages":[None]}},
    {"query":{"pages":[commons_page(extmetadata={"Artist":None})]}},
    {"query":{"pages":[commons_page(extmetadata={"Artist":{"value":None}})]}},
    {"query":{"pages":[{"imageinfo":{"invalid":"shape"}}]}},
    {"query":{"pages":[commons_page(extmetadata={"LicenseUrl":{"value":None}})]}},
])
def test_malformed_provider_data_has_explicit_failure_not_fake_no_matches(payload):
    from rss2vid_local.guest_photos import commons_candidates
    with pytest.raises(ValueError,match="Wikimedia"):
        commons_candidates(payload)


def test_camera_credits_exclude_portraits_and_disabled_logo():
    from rss2vid_local.photo_credits import rendered_credits
    credit = {"title":"Guest","author":"BC NDP","license":"CC BY 2.0",
              "source_url":SOURCE,"license_url":LICENSE}
    job = {"asset_credits":{"a"*64+".png":credit,"b"*64+".png":credit}}
    snap = {"output_id":"camera","scene":{"slots":[{"portrait":"a"*64+".png"}]},
            "brand":{"logo":"b"*64+".png"},"camera_style":{"camera_logo":False}}
    assert rendered_credits(job,snap) == []
    snap["camera_style"]["camera_logo"] = True
    assert [item["asset"] for item in rendered_credits(job,snap)] == ["b"*64+".png"]


@pytest.mark.integration
def test_real_camera_frame_is_bounded_and_replaced_recordings_are_rejected(tmp_path, monkeypatch):
    from rss2vid_local import camera, guest_photos
    from rss2vid_local.media import command
    from rss2vid_local.profile_api import PhotoSelection
    store = Store(tmp_path/"studio")
    job = prepared(store)
    movie = tmp_path/"camera.mp4"
    command(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=s=320x180:r=10",
             "-f","lavfi","-i","anullsrc=r=48000:cl=mono","-t","2","-c:v","libx264",
             "-threads","2","-c:a","aac",str(movie)],timeout=30)
    recording = camera.register(store,job["episode"]["feed"],movie)
    with store.connection() as db:
        db.execute("INSERT INTO camera_links VALUES(?,?,NULL)",(job["id"],recording["id"]))
    monkeypatch.setattr(guest_photos,"commons_lookup",lambda *args:{})
    item, = guest_photos.suggest(store,job["id"],"Christine Boyle","a"*32)["items"]
    assert item["kind"] == "camera" and item["at_us"] == 1_000_000
    assert str(tmp_path) not in str(item)
    assert guest_photos.preview(store,job["id"],"Christine Boyle","a"*32,item["id"]).startswith(b"\x89PNG")
    with movie.open("ab") as output:
        output.write(b"changed")
    payload = PhotoSelection(revision=job["revision"],speaker_id="a"*32,name="Christine Boyle",
                             candidate_id=item["id"],rights_confirmed=True)
    with pytest.raises(ValueError,match="changed|moved|replaced"):
        guest_photos.select(store,job["id"],payload)
    assert not get_show_profile(store,job["episode"]["feed"])["people"]
