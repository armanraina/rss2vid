"""Desktop OAuth, Windows user consent, and per-user token protection."""
import base64
import ctypes
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
import webbrowser
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from .store import Conflict

SCOPES = tuple("https://www.googleapis.com/auth/youtube." + suffix for suffix in ("upload", "readonly"))
TOKEN = "https://oauth2.googleapis.com/token"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"

ERROR_HELP = {
    "accessNotConfigured": (
        "YouTube Data API v3 is disabled or has never been enabled for the OAuth client project",
        "enable YouTube Data API v3 in that project's Google Cloud API Library"),
    "SERVICE_DISABLED": (
        "YouTube Data API v3 is disabled or has never been enabled for the OAuth client project",
        "enable YouTube Data API v3 in that project's Google Cloud API Library"),
    "quotaExceeded": ("YouTube project quota is exhausted", "wait for the project quota to reset"),
    "dailyLimitExceeded": ("YouTube project daily quota is exhausted", "wait for the project quota to reset"),
    "uploadLimitExceeded": ("The YouTube channel's upload limit is reached", "wait for the channel upload limit to reset"),
    "rateLimitExceeded": ("Google's request rate limit is reached", "wait before resuming this operation"),
    "invalid_grant": ("Google authorization expired or was revoked", "reconnect your YouTube account"),
    "invalid_client": ("Google rejected the configured OAuth client", "configure a valid Desktop OAuth client for Studio"),
    "invalid_scope": ("Google rejected the requested YouTube permissions", "check the OAuth client's YouTube scope configuration"),
    "insufficientPermissions": (
        "Google did not grant the required YouTube permissions",
        "reconnect your YouTube account and grant both requested YouTube permissions"),
    "ACCESS_TOKEN_SCOPE_INSUFFICIENT": (
        "Google did not grant the required YouTube permissions",
        "reconnect your YouTube account and grant both requested YouTube permissions"),
    "youtubeSignupRequired": (
        "This Google account has no YouTube channel",
        "create a YouTube channel for the intended Google account"),
    "forbidden": ("Google denied this operation", "check this account's channel permissions in YouTube Studio"),
    "access_denied": (
        "Google denied authorization",
        "check the app's Google Auth Platform audience and permitted test users"),
    "invalidTitle": ("YouTube rejected the video title", "correct the title before uploading"),
    "invalidDescription": ("YouTube rejected the video description", "correct the description before uploading"),
    "invalidCategoryId": ("YouTube rejected the video category", "select a valid YouTube category"),
    "invalidPrivacySetting": ("YouTube rejected the video visibility", "select an allowed visibility"),
    "uploadFailure": ("YouTube could not process the upload", "check the video's status in YouTube Studio"),
}


def _dpapi(data: bytes, decrypt: bool) -> bytes:
    if os.name != "nt":
        raise ValueError("YouTube account storage requires Windows user data protection")

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    dest = Blob()
    crypt = ctypes.windll.crypt32
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not fn(ctypes.byref(Blob(len(data), buffer)), None, None, None, None, 1, ctypes.byref(dest)):
        raise ValueError("Windows could not unlock or protect YouTube data for this user")
    try:
        return ctypes.string_at(dest.data, dest.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(dest.data, ctypes.c_void_p))


def protect(data):
    return _dpapi(data, False)


def unprotect(data):
    return _dpapi(data, True)


def native_confirm(message: str):
    if os.name != "nt":
        raise ValueError("YouTube actions require an interactive Windows desktop")
    # Default to No; a forged local HTTP Origin is not a user's consent.
    result = ctypes.windll.user32.MessageBoxW(None, message, "RSS2Vid Studio - confirm YouTube action",
                                              0x04 | 0x30 | 0x100 | 0x10000)
    if result != 6:
        raise ValueError("Windows confirmation declined; no action taken")


def session_url(value):
    url = urlsplit(value or "")
    if (url.scheme != "https" or url.netloc not in ("www.googleapis.com", "youtube.googleapis.com")
            or url.path != "/upload/youtube/v3/videos" or not url.query or url.fragment):
        raise ValueError("Unrecognized Google upload session; check YouTube Studio")
    return value


class GoogleError(ValueError):
    def __init__(self, message, status=0, reason=""):
        super().__init__(message)
        self.status, self.reason = status, reason


def request(client, method, url, *, allowed=(200,), **kwargs):
    try:
        response = client.request(method, url, follow_redirects=False, **kwargs)
    except httpx.RequestError:
        raise GoogleError("Connection to Google interrupted; retry this transfer, not a new upload") from None
    if response.status_code not in allowed:
        reason = ""
        try:
            error = response.json().get("error")
            candidates = [error] if isinstance(error, str) else [
                item.get("reason") for item in (error.get("errors") or []) if isinstance(item, dict)]
            if isinstance(error, dict):
                candidates += [item.get("reason") for item in (error.get("details") or [])
                               if isinstance(item, dict) and
                               item.get("@type") == "type.googleapis.com/google.rpc.ErrorInfo"]
            known = [value for value in candidates if isinstance(value, str) and value in ERROR_HELP]
            reason = next((value for value in known if value != "forbidden"), known[0] if known else "")
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        operation = {
            "/token": "Google token exchange", "/revoke": "Google grant revocation",
            "/youtube/v3/channels": "YouTube channel lookup",
            "/upload/youtube/v3/videos": "YouTube video transfer",
            "/youtube/v3/videos": "YouTube video lookup",
        }.get(urlsplit(str(url)).path, "Google request")
        if reason:
            explanation, action = ERROR_HELP[reason]
        elif response.status_code == 401:
            explanation, action = ERROR_HELP["invalid_grant"]
        elif response.status_code == 429:
            explanation, action = ERROR_HELP["rateLimitExceeded"]
        else:
            explanation = "Google rejected the request for an unrecognized reason"
            action = "check the OAuth client project's Google Cloud API error metrics"
        # Never include Google's arbitrary message, response body, request URL, or headers.
        logging.getLogger(__name__).warning("Google request failed: operation=%s status=%s reason=%s",
                                           operation, response.status_code, reason or "unrecognized")
        message = (f"{operation} failed (HTTP {response.status_code}{', ' + reason if reason else ''}): "
                   f"{explanation}; {action}")
        raise GoogleError(message, response.status_code, reason)
    return response


def channel_for(client, token):
    data = request(client, "GET", "https://www.googleapis.com/youtube/v3/channels",
                   params={"mine": "true", "part": "id,snippet", "fields": "nextPageToken,items(id,snippet/title)"},
                   headers={"Authorization": "Bearer " + token}).json()
    items = data.get("items", [])
    if len(items) != 1 or data.get("nextPageToken") or not items[0].get("id") or not items[0].get("snippet", {}).get("title"):
        raise ValueError("Select exactly one channel in Google (including your Brand channel), then reconnect")
    return {"id": items[0]["id"], "title": items[0]["snippet"]["title"]}


def browser_code(client_id, open_browser):
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result = {}

    class Callback(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, fmt, *args):
            pass  # The request line contains a short-lived authorization code.

        def do_GET(self):
            parts = urlsplit(self.path)
            params = parse_qs(parts.query)
            valid = (parts.path == "/" and self.headers.get("Host") == host and
                     hmac.compare_digest(params.get("state", [""])[0].encode(), state.encode()))
            if not valid:
                self.send_error(400, "Invalid authorization callback")
                return
            result.update(code=params.get("code", [""])[0], error=bool(params.get("error")))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(b"Return to RSS2Vid Studio to finish connecting. You can close this tab.")

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        host = f"127.0.0.1:{server.server_port}"
        redirect = f"http://{host}/"
        url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
            "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256", "access_type": "offline",
            "scope": " ".join(SCOPES), "prompt": "select_account consent"})
        if not open_browser(url):
            raise ValueError("Could not open the system browser for Google authorization")
        server.timeout = 1
        deadline = time.monotonic() + 180
        while not result and time.monotonic() < deadline:
            server.handle_request()
    if result.get("error") or not result.get("code"):
        raise ValueError("Google authorization cancelled or timed out")
    return {"code": result["code"], "code_verifier": verifier, "redirect_uri": redirect,
            "grant_type": "authorization_code"}


class Accounts:
    def __init__(self, store, client, *, confirm=native_confirm, browser=webbrowser.open_new_tab,
                 protect=protect, unprotect=unprotect):
        self.store, self.client, self.confirm, self.browser = store, client, confirm, browser
        self.protect, self.unprotect = protect, unprotect
        override = os.environ.get("RSS2VID_YOUTUBE_CLIENT")
        self.config = Path(override) if override else store.root / "youtube-client.json"
        if not override and not self.config.exists() and os.environ.get("LOCALAPPDATA"):
            shared = Path(os.environ["LOCALAPPDATA"]) / "rss2vid" / "Studio" / "youtube-client.json"
            if shared.is_file():
                self.config = shared
        with store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS youtube_account (
                    slot INTEGER PRIMARY KEY CHECK(slot=1), generation TEXT NOT NULL, secret BLOB NOT NULL,
                    verified REAL NOT NULL DEFAULT (unixepoch()));
                CREATE TABLE IF NOT EXISTS youtube_transfers (
                    id TEXT PRIMARY KEY, dedup TEXT UNIQUE NOT NULL, artifact_id TEXT NOT NULL,
                    generation TEXT NOT NULL, spec BLOB, session BLOB, status TEXT NOT NULL,
                    sent INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL, video_id TEXT, message TEXT,
                    created REAL NOT NULL DEFAULT (unixepoch()), daily_item TEXT UNIQUE);
            """)
            from .episode_status import track_tables
            track_tables(db)
        self.purge_expired()

    def purge_expired(self):
        cutoff = time.time() - 30 * 86400
        with self.store.connection() as db:
            db.execute("UPDATE youtube_transfers SET session=NULL,spec=NULL,video_id=NULL,status='check_studio',"
                       "message='Receipt expired. Check YouTube Studio.' WHERE created<? AND "
                       "(spec IS NOT NULL OR session IS NOT NULL OR video_id IS NOT NULL)", (cutoff,))
            old = db.execute("SELECT generation FROM youtube_account WHERE verified<?", (cutoff,)).fetchone()
        if old:
            self.clear(old["generation"])

    def credentials(self):
        try:
            cfg = json.loads(self.config.read_text(encoding="utf-8-sig"))["installed"]
            if all(isinstance(cfg[k], str) and cfg[k].strip() for k in ("client_id", "client_secret")):
                return {k: cfg[k] for k in ("client_id", "client_secret")}
        except (OSError, UnicodeError, ValueError, TypeError, KeyError):
            pass
        raise ValueError("Save your Google Desktop client as youtube-client.json in Studio's data folder.")

    def grant(self):
        with self.store.connection() as db:
            row = db.execute("SELECT secret FROM youtube_account WHERE slot=1").fetchone()
        if not row:
            raise ValueError("Connect your YouTube account first")
        return json.loads(self.unprotect(row["secret"]))

    def status(self):
        with self.store.connection() as db:
            connected = db.execute("SELECT 1 FROM youtube_account").fetchone()
        try:
            self.credentials()
            configured, message = True, ""
        except ValueError as err:
            configured, message = False, str(err)
        return {"configured": configured, "message": message,
                "channel": self.grant()["channel"] if connected else None}

    def connect(self):
        config = self.credentials()
        if self.status()["channel"]:
            raise Conflict("Disconnect the current channel before choosing another")
        self.confirm("Connect RSS2Vid Studio to YouTube under the privacy notice and YouTube Terms of Service? "
                     "Choose the intended Google account and channel "
                     "in your default browser. Connecting does not upload anything.")
        data = request(self.client, "POST", TOKEN, data={**config, **browser_code(config["client_id"], self.browser)}).json()
        if not data.get("refresh_token") or not data.get("access_token"):
            raise ValueError("Google did not grant offline access. Remove the app in Google Account and reconnect.")
        try:
            if not set(SCOPES).issubset(data.get("scope", "").split()):
                raise ValueError("Both YouTube upload and read-only channel identification permissions are required")
            channel = channel_for(self.client, data["access_token"])
            self.confirm(f"Connect this channel?\n\n{channel['title']}\nChannel ID: {channel['id']}\n\n"
                         "No video will be transferred until a separate upload or daily-feed consent.")
            generation = secrets.token_hex(16)
            grant = {"generation": generation, "channel": channel, "refresh_token": data["refresh_token"],
                     "client_id": config["client_id"]}
            secret = self.protect(json.dumps(grant).encode())
            with self.store.connection() as db:
                db.execute("INSERT INTO youtube_account(slot,generation,secret) VALUES(1,?,?)", (generation, secret))
        except (ValueError, OSError):
            try:
                self.revoke(data["refresh_token"])
            except GoogleError:
                pass  # The sanitized request log retains cleanup failure without hiding the original error.
            raise
        return channel

    def clear(self, generation):
        with self.store.connection() as db:
            db.execute("DELETE FROM youtube_account WHERE generation=?", (generation,))
            # Retain only a local fingerprint of possible remote side effects; no remote IDs/grants.
            db.execute("DELETE FROM youtube_transfers WHERE generation=? AND status='ready'", (generation,))
            db.execute("UPDATE youtube_transfers SET session=NULL,spec=NULL,video_id=NULL,status='check_studio',"
                       "message='Disconnected. Check YouTube Studio before uploading again.' WHERE generation=?",
                       (generation,))

    def revoke(self, token):
        request(self.client, "POST", "https://oauth2.googleapis.com/revoke", data={"token": token})

    def disconnect(self):
        grant = self.grant()
        self.confirm(f"Disconnect {grant['channel']['title']} ({grant['channel']['id']}) and stop future uploads? "
                     "This revokes this account's grants to the Google project; existing videos stay on YouTube.")
        self.clear(grant["generation"])
        try:
            self.revoke(grant["refresh_token"])
        except GoogleError as err:
            raise ValueError("Disconnected locally. Google revocation was not confirmed; remove the app at "
                             "https://myaccount.google.com/connections") from err

    def access(self, generation):
        grant = self.grant()
        if grant["generation"] != generation:
            raise ValueError("YouTube connection changed; review the destination again")
        config = self.credentials()
        if config["client_id"] != grant["client_id"]:
            raise ValueError("OAuth client changed; disconnect and reconnect this channel")
        try:
            data = request(self.client, "POST", TOKEN, data={**config, "grant_type": "refresh_token",
                           "refresh_token": grant["refresh_token"]}).json()
        except GoogleError as err:
            if err.reason == "invalid_grant":
                self.clear(generation)
            raise
        if not data.get("access_token"):
            raise ValueError("Google did not return an access token; reconnect the channel")
        token = data["access_token"]
        channel = channel_for(self.client, token)
        if channel["id"] != grant["channel"]["id"]:
            raise ValueError("Google channel does not match the confirmed channel; disconnect and reconnect")
        with self.store.connection() as db:
            grant["channel"] = channel
            db.execute("UPDATE youtube_account SET verified=?,secret=? WHERE generation=?",
                       (time.time(), self.protect(json.dumps(grant).encode()), generation))
        return token


def maintain_account(store, stopped):
    """Revalidate an active grant at most daily; never initiate consent or transfer media."""
    while not stopped.is_set():
        try:
            with httpx.Client(timeout=5, trust_env=False) as client:
                accounts = Accounts(store, client)
                with store.connection() as db:
                    old = db.execute("SELECT generation FROM youtube_account WHERE verified<?",
                                     (time.time() - 86400,)).fetchone()
                if old and not stopped.is_set():
                    accounts.access(old["generation"])
        except ValueError as exc:
            # Only known, sanitized authorization/configuration failures reach this log.
            logging.getLogger(__name__).warning("YouTube connection maintenance: %s", exc)
        stopped.wait(6 * 3600)
