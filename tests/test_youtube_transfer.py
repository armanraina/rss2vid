import json

import httpx
import pytest

from rss2vid_local import youtube as yt
from rss2vid_local.models import file_hash
from rss2vid_local.pipeline import snapshot
from rss2vid_local.store import Store
from rss2vid_local.youtube_account import Accounts, GoogleError


@pytest.fixture
def fixture(tmp_path):
    s = Store(tmp_path)
    j = s.create({"feed": "https://show.example/feed", "url": "fixture", "title": "My show"})
    j.update(source_hash="fixture", duration_us=20_000_000)
    s.save_pipeline(j)
    d = s.job_dir(j["id"]) / "outputs" / "fixture"
    d.mkdir(parents=True)
    movie = d / "video.mp4"
    movie.write_bytes(b"fixture video")
    a = s.add_artifact(j["id"], snapshot(s.get(j["id"]), "episode", False), d, {"video.mp4": file_hash(movie)})
    accounts = Accounts(s, None, confirm=lambda m: None, protect=lambda b: b[::-1], unprotect=lambda b: b[::-1])
    grant = {"generation": "g1", "channel": {"id": "a", "title": "My channel"},
             "refresh_token": "fixture", "client_id": "test"}
    with s.connection() as db:
        db.execute("INSERT INTO youtube_account(slot,generation,secret) VALUES(1,?,?)",
                   ("g1", accounts.protect(json.dumps(grant).encode())))
    accounts.access = lambda gen: "mock-access"
    return s, accounts, a, movie


def test_upload_matches_wire_contract_and_recovers_lost_final_response(fixture):
    store, accounts, a, movie = fixture
    meta = yt.UploadDetails(channel_id="a", title="Episode", description="Details", made_for_kids=False)
    with pytest.raises(ValueError, match="approved"):
        yt.prepare(accounts, a["id"], meta)
    store.decide(a["id"], "approved", "")
    intent = yt.prepare(accounts, a["id"], meta)
    assert yt.prepare(accounts, a["id"], meta)["id"] == intent["id"]
    sent = []

    def google(req):
        assert req.headers["authorization"] == "Bearer mock-access"
        sent.append(req.method)
        if req.method == "POST":
            assert req.url.params["uploadType"] == "resumable" and req.url.params["notifySubscribers"] == "false"
            body = json.loads(req.content)
            assert body["status"] == {"privacyStatus": "private", "selfDeclaredMadeForKids": False}
            assert body["snippet"]["title"] == "Episode" and body["snippet"]["description"] == "Details"
            assert req.headers["x-upload-content-length"] == str(movie.stat().st_size)
            return httpx.Response(200, headers={"Location": yt.UPLOAD + "?upload_id=fixture"})
        assert req.url.params["upload_id"] == "fixture"
        if req.content:
            assert req.content == movie.read_bytes() and req.headers["Content-Range"] == "bytes 0-12/13"
            raise httpx.ReadTimeout("lost final response")
        assert req.headers["Content-Range"] == "bytes */13"
        return httpx.Response(201, json={"id": "abc123", "snippet": {"channelId": "a"},
                                         "status": {"privacyStatus": "private"}})

    with httpx.Client(transport=httpx.MockTransport(google)) as accounts.client:
        with pytest.raises(GoogleError, match="interrupted"):
            yt.transfer(accounts, intent["id"], lambda *_: None)
        assert yt.transfer(accounts, intent["id"], lambda *_: None)["video_id"] == "abc123"
        assert yt.transfer(accounts, intent["id"], lambda *_: None)["status"] == "uploaded"
    assert sent == ["POST", "PUT", "PUT"]


def test_transfer_rechecks_approval_and_bytes_before_google(fixture):
    s, accounts, a, movie = fixture
    s.decide(a["id"], "approved", "")
    intent = yt.prepare(accounts, a["id"], yt.UploadDetails(channel_id="a", title="X", made_for_kids=True))
    movie.write_bytes(b"not the approved movie")
    with pytest.raises(ValueError, match="corrupt"):
        yt.transfer(accounts, intent["id"], lambda *_: None)
    movie.write_bytes(b"fixture video")
    s.decide(a["id"], "rejected", "")
    with pytest.raises(ValueError, match="approved"):
        yt.transfer(accounts, intent["id"], lambda *_: None)
    s.decide(a["id"], "approved", "watched again")
    meta = yt.UploadDetails(channel_id="a", title="X", made_for_kids=True)
    assert yt.prepare(accounts, a["id"], meta)["status"] == "ready"


def test_licensed_photo_credits_are_exactly_reviewed_exported_and_required_for_upload(fixture):
    from rss2vid_local.images import save_image
    from rss2vid_local.photo_credits import credit_text
    from test_profiles import picture
    s,accounts,old,movie = fixture
    job = s.get(old["job_id"])
    logo = save_image(s.job_dir(job["id"])/"assets",picture())
    job["brand"]["logo"] = logo
    job["asset_credits"] = {logo:{"title":"Guest photo","author":"BC NDP","license":"CC BY 2.0",
        "source_url":"https://commons.wikimedia.org/?curid=123",
        "license_url":"https://creativecommons.org/licenses/by/2.0/"}}
    s.save_pipeline(job)
    snap = snapshot(s.get(job["id"]),"episode",False)
    artifact = s.add_artifact(job["id"],snap,movie.parent,{"video.mp4":file_hash(movie)})
    s.decide(artifact["id"],"approved","Watched this exact version")
    credits = credit_text(snap)
    assert s.artifact(artifact["id"])["photo_credit_text"] == credits
    exported = s.export(job["id"],artifact_id=artifact["id"])
    assert (exported/"episode"/artifact["key"]/"photo-credits.txt").read_text(encoding="utf-8").strip() == credits
    confirms = []
    accounts.confirm = confirms.append
    meta = yt.UploadDetails(channel_id="a",title="Episode",made_for_kids=False)
    with pytest.raises(ValueError,match="photo credits"):
        yt.prepare(accounts,artifact["id"],meta)
    assert not confirms
    meta = yt.UploadDetails(**{**meta.model_dump(),"description":"Episode notes\n\n"+credits})
    intent = yt.prepare(accounts,artifact["id"],meta)
    assert credits in confirms[0]
    with s.connection() as db:
        spec = json.loads(accounts.unprotect(db.execute(
            "SELECT spec FROM youtube_transfers WHERE id=?",(intent["id"],)).fetchone()[0]))
    assert spec["meta"]["description"] == meta.description
    assert movie.read_bytes() == b"fixture video"


def test_unstarted_metadata_can_change_but_started_metadata_cannot(fixture):
    s, accounts, a, _ = fixture
    s.decide(a["id"],"approved","")
    meta = yt.UploadDetails(channel_id="a",title="First",made_for_kids=False)
    initial = yt.prepare(accounts,a["id"],meta)
    revised = yt.prepare(accounts,a["id"],meta.model_copy(update={"title":"Second"}))
    assert revised["id"] != initial["id"]
    with s.connection() as db:
        db.execute("UPDATE youtube_transfers SET session=?,status='paused' WHERE id=?",
                   (accounts.protect((yt.UPLOAD+"?upload_id=test").encode()),revised["id"]))
    with pytest.raises(ValueError, match="different settings"):
        yt.prepare(accounts,a["id"],meta)


def test_daily_is_private_and_bound_to_live_feed_channel_and_grant(fixture):
    s, accounts, a, _ = fixture
    with pytest.raises(ValueError, match="channel"):
        yt.daily_authorization(accounts, "https://show.example/feed", "wrong", True)
    wrong = yt.daily_authorization(accounts, "https://another.example/feed", "a", True)
    with pytest.raises(ValueError, match="feed"):
        yt.daily(accounts, a["id"], wrong, lambda: True, lambda *_: None)
    proof = yt.daily_authorization(accounts, "https://show.example/feed", "a", True)
    with pytest.raises(ValueError, match="enrollment"):
        yt.daily(accounts, a["id"], proof, lambda: False, lambda *_: None)
    def accept(req):
        if req.method == "POST":
            assert json.loads(req.content)["status"] == {"privacyStatus": "private", "selfDeclaredMadeForKids": True}
            return httpx.Response(200, headers={"Location": yt.UPLOAD + "?id=test"})
        return httpx.Response(201, json={"id": "test1","status": {"privacyStatus": "private"},"snippet": {"channelId":"a"}})
    with httpx.Client(transport=httpx.MockTransport(accept)) as accounts.client:
        result = yt.daily(accounts, a["id"], proof, lambda: True, lambda *_: None)
    assert result["video_id"] == "test1"
    assert s.artifact(a["id"])["decision"] == "needs review"


@pytest.mark.parametrize("visibility", ["public", "unlisted"])
def test_manual_metadata_accepts_user_selected_visibility(fixture, visibility):
    s, accounts, a, _ = fixture
    s.decide(a["id"], "approved", "")
    seen = []
    accounts.confirm = seen.append
    yt.prepare(accounts, a["id"], yt.UploadDetails(channel_id="a", title="Episode",
                                                  visibility=visibility, made_for_kids=False))
    assert visibility.upper() in seen[-1] and "My channel" in seen[-1]


def test_308_offset_expired_session_and_explicit_reconciliation(fixture, monkeypatch):
    s, accounts, a, movie = fixture
    monkeypatch.setattr(yt, "CHUNK", 8)
    s.decide(a["id"], "approved", "")
    meta = yt.UploadDetails(channel_id="a", title="A", made_for_kids=False)
    intent = yt.prepare(accounts, a["id"], meta)
    sent = []

    def server(req):
        if req.method == "POST":
            sent.append("start")
            return httpx.Response(200, headers={"Location": yt.UPLOAD+"?upload_id=test"})
        span = req.headers["Content-Range"]
        sent.append(span)
        if span == "bytes 0-7/13":
            return httpx.Response(308, headers={"Range":"bytes=0-7"})
        if span == "bytes 8-12/13":
            assert req.content == movie.read_bytes()[8:]
            raise httpx.ReadTimeout("test")
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(server)) as accounts.client:
        with pytest.raises(GoogleError):
            yt.transfer(accounts, intent["id"], lambda *_: None)
        with pytest.raises(ValueError, match="expired"):
            yt.transfer(accounts, intent["id"], lambda *_: None)
        with pytest.raises(ValueError, match="unknown outcome"):
            yt.prepare(accounts, a["id"], meta)
        confirmed = []
        accounts.confirm = confirmed.append
        yt.reconcile(accounts, a["id"])
        assert "no copy" in confirmed[-1]
        assert yt.prepare(accounts, a["id"], meta)["id"] != intent["id"]
    assert sent == ["start","bytes 0-7/13","bytes 8-12/13","bytes */13"]


def test_negative_remote_processing_status_is_not_success(fixture):
    s, accounts, a, _ = fixture
    s.decide(a["id"], "approved", "")
    intent = yt.prepare(accounts, a["id"], yt.UploadDetails(channel_id="a", title="A", made_for_kids=True))
    def google(req):
        if req.method == "POST":
            return httpx.Response(200, headers={"Location": yt.UPLOAD+"?upload_id=test"})
        return httpx.Response(201, json={"id":"vid", "snippet":{"channelId":"a"},
            "status":{"privacyStatus":"private", "uploadStatus":"rejected"}})
    with httpx.Client(transport=httpx.MockTransport(google)) as accounts.client:
        with pytest.raises(ValueError, match="rejected"):
            yt.transfer(accounts, intent["id"], lambda *_: None)


def test_quota_failure_preserves_retry_without_sending_bytes(fixture):
    s, accounts, a, _ = fixture
    s.decide(a["id"], "approved", "")
    meta = yt.UploadDetails(channel_id="a", title="A", made_for_kids=False)
    intent = yt.prepare(accounts, a["id"], meta)
    def quota(req):
        assert req.method == "POST"
        return httpx.Response(403,json={"error":{"errors":[{"reason":"quotaExceeded"}]}})
    with httpx.Client(transport=httpx.MockTransport(quota)) as accounts.client:
        with pytest.raises(GoogleError, match="quota"):
            yt.transfer(accounts,intent["id"],lambda *_: None)
    retry = yt.prepare(accounts,a["id"],meta)
    assert retry["status"] == "ready" and retry["id"] == intent["id"] and retry["sent"] == 0


def test_daily_retry_never_inserts_another_version_of_same_episode(fixture):
    s, accounts, a, _ = fixture
    feed = "https://show.example/feed"
    proof = yt.daily_authorization(accounts, feed, "a", False)
    calls = []
    def server(req):
        calls.append(req.method)
        if req.method == "POST":
            return httpx.Response(200,headers={"Location":yt.UPLOAD+"?upload_id=test"})
        return httpx.Response(201,json={"id":"vid","snippet":{"channelId":"a"},"status":{"privacyStatus":"private"}})
    with httpx.Client(transport=httpx.MockTransport(server)) as accounts.client:
        yt.daily(accounts, a["id"], proof, lambda:True, lambda *_:None)
        j = s.edit(a["job_id"],0,{"title":"Another version"})
        d = s.job_dir(j["id"]) / "outputs" / "new"
        d.mkdir()
        f = d/"video.mp4"
        f.write_bytes(b"new rendition")
        other = s.add_artifact(j["id"],snapshot(j,"episode",False),d,{"video.mp4":file_hash(f)})
        with pytest.raises(ValueError,match="episode already"):
            yt.daily(accounts, other["id"], proof, lambda:True, lambda *_:None)
    assert calls == ["POST","PUT"]
