import pytest
from rss2vid_local.intake import validate_addresses, validate_url, parse_feed


@pytest.mark.parametrize("addresses", [["127.0.0.1"], ["8.8.8.8", "10.0.0.1"], ["::1"]])
def test_private_destination_is_rejected(addresses):
    with pytest.raises(ValueError, match="public"):
        validate_addresses(addresses)


@pytest.mark.parametrize("url", ["http://example.org", "https://user:pass@example.org",
                               "https://example.org:444", "file:///secret"])
def test_unsafe_url_is_rejected(url):
    with pytest.raises(ValueError):
        validate_url(url)


def test_guid_is_not_download_url():
    feed = b"""<rss version="2.0"><channel><title>Show</title><item><title>Episode</title>
    <guid>opaque identifier</guid><enclosure url="https://example.org/a.mp3"
    length="123" type="audio/mpeg"/></item></channel></rss>"""
    result = parse_feed(feed, "https://example.org/feed")
    assert result["episodes"][0]["url"] == "https://example.org/a.mp3"
    assert result["episodes"][0]["guid"] == "opaque identifier"


@pytest.mark.parametrize("raw,expected",[("42",42),(" 007 ",7),("",None),("0",None),
                                        ("-2",None),("1.5",None),("Episode 3",None),
                                        ("9999999999",None),("４２",None)])
def test_episode_number_requires_explicit_positive_itunes_item_value(raw,expected):
    feed = (f'<rss xmlns:pod="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>'
            f'<pod:episode>99</pod:episode><item><title>Episode 88</title><guid>77</guid>'
            f'<pod:episode>{raw}</pod:episode></item><item><title>Episode 66</title>'
            '</item></channel></rss>').encode()
    episodes = parse_feed(feed,"https://example.org/feed")["episodes"]
    assert episodes[0].get("episode_number") == expected
    assert episodes[1].get("episode_number") is None


def test_wrong_itunes_namespace_is_not_episode_number_metadata():
    feed = b'<rss xmlns:itunes="https://example.org/not-itunes"><channel><item><itunes:episode>42</itunes:episode></item></channel></rss>'
    assert parse_feed(feed,"https://example.org/feed")["episodes"][0].get("episode_number") is None


def test_show_artwork_is_retained_with_selected_episode():
    feed=b"""<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
    <channel><title>Show</title><itunes:image href="cover.png"/>
    <item><title>Episode</title><enclosure url="https://example.org/a.mp3" type="audio/mpeg"/>
    </item></channel></rss>"""
    result=parse_feed(feed,"https://example.org/feed.xml")
    assert result["artwork"]=="https://example.org/cover.png"
    assert result["episodes"][0]["artwork"]==result["artwork"]


@pytest.mark.parametrize("art", [
    '<image><url>standard.jpg</url></image>',
    '<itunes:image href="standard.jpg"/>',
])
def test_channel_image_formats_do_not_pick_episode_artwork(art):
    feed = ('<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel><title>Show</title>'
            +art+'<item><title>Episode</title><itunes:image href="episode.jpg"/>'
            '<enclosure url="https://example.org/a.mp3" type="audio/mpeg"/></item></channel></rss>')
    result = parse_feed(feed.encode(),"https://example.org/feed")
    assert result["artwork"] == "https://example.org/standard.jpg"


def test_itunes_channel_icon_takes_precedence_over_standard_thumbnail():
    feed = b"""<rss xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>
    <itunes:image href="podcast.jpg"/><image><url>small.jpg</url></image>
    <item><title>Episode</title></item></channel></rss>"""
    assert parse_feed(feed,"https://example.org/feed")["artwork"] == "https://example.org/podcast.jpg"


def test_entities_are_rejected():
    with pytest.raises(ValueError, match="DTD"):
        parse_feed(b'<!DOCTYPE rss [<!ENTITY x "boom">]><rss/>', "https://example.org")


def test_missing_enclosure_remains_visible():
    feed = b"<rss><channel><item><title>No audio</title></item></channel></rss>"
    assert parse_feed(feed, "https://example.org")["episodes"][0]["enclosures"] == []


def test_stream_cap_without_content_length(tmp_path, monkeypatch):
    from rss2vid_local import intake
    class Response:
        status = 200
        def getheader(self, name, default=None):
            return default
        def read(self, size):
            return b"x" * 20
    class Connection:
        def __init__(self, host, address):
            assert host == "example.org" and address == "8.8.8.8"
        def request(self, *args, **kwargs):
            pass
        def getresponse(self):
            return Response()
        def close(self):
            pass
    monkeypatch.setattr(intake.socket, "getaddrinfo", lambda *a, **k: [(None,None,None,None,("8.8.8.8",443))])
    monkeypatch.setattr(intake, "PinnedHTTPS", Connection)
    with pytest.raises(ValueError, match="byte limit"):
        intake.stream_download("https://example.org/a.mp3", tmp_path / "audio", 10, 5)


def test_redirect_is_revalidated_not_automatically_followed(tmp_path, monkeypatch):
    from rss2vid_local import intake
    class Response:
        status = 302
        def getheader(self, name, default=None):
            return "http://127.0.0.1/secret" if name == "Location" else default
    class Connection:
        def __init__(self, host, address):
            pass
        def request(self, *args, **kwargs):
            pass
        def getresponse(self):
            return Response()
        def close(self):
            pass
    monkeypatch.setattr(intake.socket, "getaddrinfo", lambda *a, **k: [(None,None,None,None,("8.8.8.8",443))])
    monkeypatch.setattr(intake, "PinnedHTTPS", Connection)
    with pytest.raises(ValueError, match="HTTPS"):
        intake.stream_download("https://example.org/a.mp3", tmp_path / "audio", 10, 5)
