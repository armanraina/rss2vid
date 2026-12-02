import html
import http.client
import ipaddress
import re
import shutil
import socket
import ssl
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import feedparser
from defusedxml import ElementTree

FEED_LIMIT = 10 * 1024 * 1024
MEDIA_LIMIT = 1024 * 1024 * 1024
RESERVE = 1024 * 1024 * 1024


def validate_url(url: str):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.port not in (None, 443)):
        raise ValueError("Use a public HTTPS URL on port 443 without credentials")
    if len(url) > 8192 or any(ord(c) < 32 for c in url):
        raise ValueError("URL is too long or contains control characters")
    return parsed


def validate_addresses(addresses: list[str]):
    if not addresses:
        raise ValueError("Host did not resolve to a public address")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise ValueError("Only public destinations are allowed")
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped and not ip.ipv4_mapped.is_global:
            raise ValueError("Only public destinations are allowed")


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host: str, address: str):
        super().__init__(host, port=443, timeout=10, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        # DNS is resolved/validated once; the socket uses that exact numeric address.
        family = socket.AF_INET6 if ":" in self.address else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(10)
        try:
            sock.connect((self.address, 443))
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
            self.sock.settimeout(30)
        except Exception:
            sock.close()
            raise


def stream_download(url: str, destination: Path, limit: int, deadline: int, progress=None):
    began = time.monotonic()
    target = url
    for _ in range(6):
        parsed = validate_url(target)
        host = parsed.hostname.encode("idna").decode("ascii")
        addresses = list(dict.fromkeys(r[4][0] for r in
                         socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)))
        validate_addresses(addresses)
        connection = PinnedHTTPS(host, addresses[0])
        try:
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            connection.request("GET", path, headers={"User-Agent": "rss2vid-local/0.1",
                                                     "Accept-Encoding": "identity"})
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location:
                    raise ValueError("Media redirect has no destination")
                target = urljoin(target, location)
                continue
            if response.status != 200:
                raise ValueError(f"Download failed: HTTP {response.status} from {host}")
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ValueError("Compressed HTTP responses are unsupported; use an uncompressed feed")
            length = response.getheader("Content-Length")
            if length is not None and (not length.isdigit() or int(length) > limit):
                raise ValueError("Advertised download size exceeds the limit or is invalid")
            total = int(length) if length else None
            count = 0
            with destination.open("wb") as output:
                while True:
                    if time.monotonic() - began > deadline:
                        raise ValueError("Download deadline exceeded; retry explicitly")
                    block = response.read(65536)
                    if not block:
                        break
                    count += len(block)
                    if count > limit:
                        raise ValueError("Download byte limit exceeded")
                    if shutil.disk_usage(destination.parent).free < RESERVE + len(block):
                        raise ValueError("Less than 1 GiB disk reserve; free space before retry")
                    output.write(block)
                    if progress:
                        progress(min(0.99, count / total) if total else 0,
                                 f"Downloaded {count / 1048576:.1f} MiB")
            if count == 0 or (total is not None and count != total):
                raise ValueError("Download empty or incomplete")
            return {"host": host, "bytes": count, "content_type": response.getheader("Content-Type", "")}
        except (OSError, http.client.HTTPException) as error:
            raise ValueError(f"Network/TLS download failed from {host}: {type(error).__name__}") from error
        finally:
            connection.close()
    raise ValueError("More than five redirects; download refused")


def parse_feed(data: bytes, url: str) -> dict:
    if len(data) > FEED_LIMIT:
        raise ValueError("Feed exceeds 10 MiB")
    try:
        tree = ElementTree.fromstring(data, forbid_dtd=True, forbid_entities=True,
                                      forbid_external=True)
    except Exception as error:
        raise ValueError("Feed must be valid XML without DTD/entities") from error
    if sum(1 for element in tree.iter() if element.tag.split("}")[-1] in ("item", "entry")) > 5000:
        raise ValueError("Feed exceeds 5,000 items")
    parsed = feedparser.parse(data)
    show = parsed.feed.get("title", "Podcast")
    show_description = html.unescape(re.sub("<[^>]*>", " ", parsed.feed.get("description", "")))[:6000]
    channel = next((child for child in tree if child.tag.split("}")[-1] == "channel"), tree)
    podcast_image = channel.find("{http://www.itunes.com/dtds/podcast-1.0.dtd}image")
    standard_image = next((child for child in channel if child.tag == "image"), None)
    standard_url = standard_image.findtext("url", "") if standard_image is not None else ""
    artwork = ((podcast_image.get("href", "") if podcast_image is not None else "") or
               standard_url.strip() or parsed.feed.get("image", {}).get("href", ""))
    artwork = urljoin(url, artwork) if artwork else ""
    items = [node for node in tree.iter() if node.tag in (
        "item","{http://purl.org/rss/1.0/}item","{http://www.w3.org/2005/Atom}entry")]
    from .models import podcast_episode_number
    from .catalog import publication
    episodes = []
    for index, item in enumerate(parsed.entries):
        enclosures = [{"url": e.get("href", ""), "type": e.get("type", ""),
                       "length": e.get("length", "")}
                      for e in item.get("enclosures", [])
                      if e.get("type", "").startswith("audio/")]
        description = html.unescape(re.sub("<[^>]*>", "", item.get("summary", "")))[:6000]
        notes = " ".join(part.get("value", "") for part in item.get("content", []))[:12000]
        notes = html.unescape(re.sub("<[^>]*>", " ", notes))[:6000]
        number = (podcast_episode_number(items[index].findtext(
            "{http://www.itunes.com/dtds/podcast-1.0.dtd}episode",""))
                  if len(items) == len(parsed.entries) else None)
        date = item.get("published","")
        runtime = str(item.get("itunes_duration", "")).strip()
        runtime_us = None
        if re.fullmatch(r"\d{1,5}(?::[0-5]\d){0,2}", runtime):
            seconds = 0
            for part in runtime.split(":"):
                seconds = seconds * 60 + int(part)
            if 0 < seconds <= 14400:
                runtime_us = seconds * 1_000_000
        publication_date,published_at = publication(date)
        item_artwork = item.get("image", {}).get("href","")
        episodes.append({"feed": url, "show": show[:100], "artwork": artwork, "index": index,
                         "item_artwork":urljoin(url,item_artwork) if item_artwork else "",
                         "episode_number":number,
                         "guid": item.get("id", ""), "title": item.get("title", "Untitled")[:200],
                         "date":date,"publication_date":publication_date,"description":description,
                         "show_description":show_description,"show_notes":notes,
                         "published_at":published_at,"rss_duration_us":runtime_us,
                         "enclosures": enclosures,
                         "url": enclosures[0]["url"] if len(enclosures) == 1 else ""})
    if not episodes:
        raise ValueError("No episodes found in this feed")
    return {"show": show, "language": parsed.feed.get("language", "en"),
            "artwork": artwork,
            "episodes": episodes}


def load_feed(url: str, root: Path) -> dict:
    validate_url(url)
    from .models import identifier
    temp = root / f"feed-{identifier()}.xml"
    try:
        stream_download(url, temp, FEED_LIMIT, 300)
        from .catalog import remember
        from .store import Store
        return remember(Store(root),url,parse_feed(temp.read_bytes(),url))
    finally:
        temp.unlink(missing_ok=True)
