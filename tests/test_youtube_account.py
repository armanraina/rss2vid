import base64
import hashlib
import json
import os
import threading
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import urlopen

import httpx
import pytest

from rss2vid_local import youtube_account as yt
from rss2vid_local.store import Store


def test_desktop_callback_and_google_shapes(tmp_path):
    seen = {}

    def browser(url):
        parsed = urlsplit(url)
        assert parsed.netloc == "accounts.google.com"
        p = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        assert set(p["scope"].split()) == set(yt.SCOPES)
        assert p["code_challenge_method"] == "S256" and "select_account" in p["prompt"]
        seen.update(p)

        def callback():
            with urlopen(p["redirect_uri"] + "?" + urlencode({"code": "test-code", "state": p["state"]}),
                         timeout=5) as response:
                assert response.status == 200
        threading.Thread(target=callback).start()
        return True

    def reply(req):
        if req.url.host == "oauth2.googleapis.com" and req.url.path == "/token":
            form = parse_qs(req.content.decode())
            expected = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"][0].encode()).digest())
            assert expected.rstrip(b"=").decode() == seen["code_challenge"]
            assert form["code"] == ["test-code"] and form["redirect_uri"] == [seen["redirect_uri"]]
            return httpx.Response(200, json={"refresh_token": "fixture-grant", "access_token": "fixture-access",
                                             "scope": " ".join(yt.SCOPES)})
        if req.url.path == "/youtube/v3/channels":
            assert req.url.params["mine"] == "true" and req.headers["authorization"] == "Bearer fixture-access"
            return httpx.Response(200, json={"items": [{"id": "channel-A", "snippet": {"title": "Show"}}]})
        assert req.url.host == "oauth2.googleapis.com" and req.url.path == "/revoke"
        assert parse_qs(req.content.decode()) == {"token": ["fixture-grant"]}
        return httpx.Response(200)

    store = Store(tmp_path)
    (tmp_path / "youtube-client.json").write_text(json.dumps({"installed": {
        "client_id": "desktop", "client_secret": "fixture-client"}}))
    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        accounts = yt.Accounts(store, client, confirm=lambda msg: None, browser=browser,
                               protect=lambda b: b[::-1], unprotect=lambda b: b[::-1])
        channel = accounts.connect()
        assert channel == {"id": "channel-A", "title": "Show"}
        assert accounts.status()["channel"] == channel
        with store.connection() as db:
            assert b"fixture-grant" not in db.execute("SELECT secret FROM youtube_account").fetchone()[0]
        accounts.disconnect()
        assert accounts.status()["channel"] is None


def test_missing_configuration_and_no_plaintext_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("RSS2VID_YOUTUBE_CLIENT", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    accounts = yt.Accounts(Store(tmp_path), None)
    assert not accounts.status()["configured"]
    with pytest.raises(ValueError, match="youtube-client.json"):
        accounts.connect()
    if os.name == "nt":
        value = yt.protect(b"roundtrip fixture")
        assert b"roundtrip fixture" not in value and yt.unprotect(value) == b"roundtrip fixture"
    else:
        with pytest.raises(ValueError, match="Windows"):
            yt.protect(b"roundtrip fixture")


def test_saved_studio_client_survives_restart_without_launch_environment(tmp_path, monkeypatch):
    shared = tmp_path / "local" / "rss2vid" / "Studio" / "youtube-client.json"
    shared.parent.mkdir(parents=True)
    shared.write_text(json.dumps({"installed": {"client_id": "desktop", "client_secret": "fixture"}}))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("RSS2VID_YOUTUBE_CLIENT", str(shared))
    store = Store(tmp_path / "different-data")
    assert yt.Accounts(store, None).status()["configured"]
    monkeypatch.delenv("RSS2VID_YOUTUBE_CLIENT")
    restarted = yt.Accounts(store, None)
    assert restarted.status()["configured"]
    assert restarted.config == shared
    assert not (store.root / "youtube-client.json").exists()
    local = store.root / "youtube-client.json"
    local.write_text(json.dumps({"installed": {"client_id": "local", "client_secret": "fixture"}}))
    assert yt.Accounts(store, None).credentials()["client_id"] == "local"
    monkeypatch.setenv("RSS2VID_YOUTUBE_CLIENT", str(shared))
    assert yt.Accounts(store, None).credentials()["client_id"] == "desktop"
    monkeypatch.setenv("RSS2VID_YOUTUBE_CLIENT", str(tmp_path / "missing.json"))
    assert not yt.Accounts(store, None).status()["configured"]


def test_no_channel_guessing_or_redirection():
    def two(_):
        return httpx.Response(200, json={"items": [{"id": "a", "snippet": {"title": "one"}},
                                                    {"id": "b", "snippet": {"title": "two"}}]})
    with httpx.Client(transport=httpx.MockTransport(two)) as client:
        with pytest.raises(ValueError, match="one channel"):
            yt.channel_for(client, "test")
    for location in ("http://www.googleapis.com/upload/youtube/v3/videos?upload_id=test",
                     "https://other.invalid/upload/youtube/v3/videos?upload_id=test",
                     "https://www.googleapis.com@other.invalid/upload/youtube/v3/videos"):
        with pytest.raises(ValueError, match="session"):
            yt.session_url(location)


def test_refresh_revocation_drops_local_channel_and_aged_receipt(tmp_path):
    store = Store(tmp_path)
    (tmp_path/"youtube-client.json").write_text(json.dumps({"installed":{"client_id":"test","client_secret":"abc"}}))
    grant = {"generation":"g","client_id":"test","refresh_token":"fixture","channel":{"id":"a","title":"A"}}
    def revoked(req):
        assert req.url.path == "/token" and b"grant_type=refresh_token" in req.content
        return httpx.Response(400,json={"error":"invalid_grant"})
    with httpx.Client(transport=httpx.MockTransport(revoked)) as client:
        a = yt.Accounts(store,client,protect=lambda b:b[::-1],unprotect=lambda b:b[::-1])
        with store.connection() as db:
            db.execute("INSERT INTO youtube_account(slot,generation,secret) VALUES(1,'g',?)", (a.protect(json.dumps(grant).encode()),))
            db.execute("INSERT INTO youtube_transfers(id,dedup,artifact_id,generation,status,total,video_id,created) "
                       "VALUES('i','local-hash','a','g','uploaded',10,'remote-id',1)")
        a.purge_expired()
        with store.connection() as db:
            assert db.execute("SELECT video_id FROM youtube_transfers").fetchone()[0] is None
        with pytest.raises(yt.GoogleError, match="revoked"):
            a.access("g")
        assert a.status()["channel"] is None


@pytest.mark.parametrize(("reason", "explanation", "action"), [
    ("accessNotConfigured", "YouTube Data API v3 is disabled", "enable YouTube Data API v3"),
    ("SERVICE_DISABLED", "YouTube Data API v3 is disabled", "enable YouTube Data API v3"),
    ("quotaExceeded", "project quota", "wait for the project quota to reset"),
    ("insufficientPermissions", "required YouTube permissions", "reconnect"),
    ("youtubeSignupRequired", "no YouTube channel", "create a YouTube channel"),
    ("forbidden", "denied this operation", "check this account's channel permissions"),
    ("access_denied", "denied authorization", "check the app's Google Auth Platform audience"),
])
def test_google_403_explains_recognized_reason_without_exposing_payload(reason, explanation, action, caplog):
    error = {"code": 403, "message": "fixture-secret must never escape",
             "errors": [{"reason": reason}]}
    if reason == "SERVICE_DISABLED":
        error = {"code": 403, "errors": [{"reason": "forbidden"}],
                 "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo",
                              "reason": reason, "metadata": {"secret": "fixture-secret"}}]}
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(403, json={"error": error}))) as client:
        with pytest.raises(yt.GoogleError) as caught:
            yt.channel_for(client, "fixture-secret")
    err = caught.value
    assert err.status == 403 and err.reason == reason
    assert explanation in str(err) and action in str(err)
    assert "channel lookup" in str(err)
    assert "fixture-secret" not in str(err) + caplog.text
    assert "status=403" in caplog.text and f"reason={reason}" in caplog.text


@pytest.mark.parametrize("body", [
    None, [], {"error": None}, {"error": {"errors": [None]}},
    {"error": {"errors": [{"reason": "fixture-secret"}], "message": "fixture-secret"}},
])
def test_unknown_google_403_stays_sanitized_and_does_not_guess(body, caplog):
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(403, json=body))) as client:
        with pytest.raises(yt.GoogleError) as caught:
            yt.channel_for(client, "fixture-secret")
    assert caught.value.reason == ""
    assert "unrecognized reason" in str(caught.value)
    assert "disabled" not in str(caught.value)
    assert "fixture-secret" not in str(caught.value) + caplog.text


def test_failed_cleanup_does_not_mask_post_callback_channel_error(tmp_path, monkeypatch):
    monkeypatch.setattr(yt, "browser_code", lambda *args: {"code": "fixture-code"})
    (tmp_path / "youtube-client.json").write_text(json.dumps({"installed": {
        "client_id": "desktop", "client_secret": "fixture-client"}}))
    operations = []

    def google(req):
        operations.append(req.url.path)
        if req.url.path == "/token":
            return httpx.Response(200, json={"refresh_token": "fixture-refresh",
                                             "access_token": "fixture-access", "scope": " ".join(yt.SCOPES)})
        reason = "accessNotConfigured" if req.url.path.endswith("/channels") else "invalid_grant"
        return httpx.Response(403, json={"error": {"errors": [{"reason": reason}]}})

    with httpx.Client(transport=httpx.MockTransport(google)) as client:
        accounts = yt.Accounts(Store(tmp_path), client, confirm=lambda msg: None)
        with pytest.raises(yt.GoogleError) as caught:
            accounts.connect()
    assert caught.value.reason == "accessNotConfigured"
    assert "channel lookup" in str(caught.value)
    assert operations == ["/token", "/youtube/v3/channels", "/revoke"]
    with accounts.store.connection() as db:
        assert db.execute("SELECT COUNT(*) FROM youtube_account").fetchone()[0] == 0
