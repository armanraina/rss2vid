import json

import pytest
from fastapi.testclient import TestClient

from rss2vid_local.api import create_app
from rss2vid_local.models import Speaker, SpeakerTurn
from rss2vid_local.store import Store
from test_library import FEED, episode


@pytest.mark.parametrize("title,description,expected", [
    ("Councillor Christine Boyle on Housing and the 2022 Election",
     "We speak to Councillor Christine Boyle of OneCity on the Housing Supply Act.", "Christine Boyle"),
    ("US Elections with Idan Kashani",
     "Continuing our coverage we speak to Berkeley exchange student, Idan Kashani.", "Idan Kashani"),
    ("Special Guest Musician Sarah Pratt and India or Bharat",
     "In this episode, we have musician Sarah Pratt, who makes the music for our show.", "Sarah Pratt"),
    ("Housing and the Vancouver Election", "We discuss current affairs.", ""),
    ("With Christine Boyle and Sarah Pratt", "Our guests Christine Boyle and Sarah Pratt join us.", ""),
    ("Housing", "<script>With Imaginary Guest</script>We speak to Councillor Christine Boyle.", "Christine Boyle"),
])
def test_guest_hint_uses_explicit_rss_introductions_not_topic_guesses(title, description, expected):
    from rss2vid_local.guest_review import suggested_name
    value = {"title":title, "episode":{"title":title,"description":description}, "speakers":[]}
    assert suggested_name(value) == expected


def test_guest_hint_does_not_name_a_second_voice_after_the_named_guest_is_confirmed():
    from rss2vid_local.guest_review import suggested_name
    value = {"episode":{"title":"With Christine Boyle"}, "speakers":[
        {"name":"Christine Boyle","confirmed":True}]}
    assert suggested_name(value) == ""


def prepared(store, number=1, feed=FEED):
    value = store.create({**episode(number),"feed":feed,
                          "title":"Councillor Christine Boyle on Housing"})
    value.update(duration_us=120_000_000,stage="prepared",
                 speakers=[Speaker(id="a"*32,label="Speaker 1").model_dump()],
                 speaker_turns=[SpeakerTurn(start_us=0,end_us=80_000_000,
                                            speaker_id="a"*32).model_dump()])
    store.save_pipeline(value)
    return value


def test_guest_queue_is_indexed_paginated_conditional_and_never_opens_hot_jobs(tmp_path, monkeypatch):
    store = Store(tmp_path)
    first, second = prepared(store,1), prepared(store,2)
    prepared(store,3,"https://example.net/another")
    app = create_app(tmp_path,start_worker=False)
    with store.connection() as db:
        before = [tuple(row) for row in db.execute("SELECT id,data FROM jobs ORDER BY id")]
    def forbidden(*args, **kwargs):
        pytest.fail("Guest queue GET must read the cached indexed projection only")
    monkeypatch.setattr(Store,"get",forbidden)
    monkeypatch.setattr("rss2vid_local.episode_status.speaker_readiness",forbidden)
    with TestClient(app,base_url="http://127.0.0.1:8765") as client:
        response = client.get("/api/library/guests",params={"feed":FEED,"limit":1})
        assert response.status_code == 200,response.text
        body = response.json()
        assert body["total"] == 2 and body["has_more"]
        row = body["items"][0]
        assert row["name"] == "Christine Boyle" and row["speaker_id"] == "a"*32
        assert row["job_id"] in (first["id"],second["id"])
        etag = response.headers["etag"]
        assert client.get("/api/library/guests",params={"feed":FEED,"limit":1},
                          headers={"If-None-Match":etag}).status_code == 304
        following = client.get("/api/library/guests",params={"feed":FEED,"limit":1,"offset":1},
                               headers={"If-None-Match":etag})
        assert following.status_code == 200 and not following.json()["has_more"]
        assert following.json()["items"][0]["job_id"] != row["job_id"]
        other = client.get("/api/library/guests",params={"feed":"https://example.net/another","limit":1},
                           headers={"If-None-Match":etag})
        assert other.status_code == 200 and other.json()["total"] == 1
    with store.connection() as db:
        assert before == [tuple(row) for row in db.execute("SELECT id,data FROM jobs ORDER BY id")]


def test_guest_queue_updates_after_exclusion_and_backfills_old_projections_without_editing_jobs(tmp_path):
    from rss2vid_local.guest_review import queue
    store = Store(tmp_path)
    value = prepared(store)
    with store.connection() as db:
        before = db.execute("SELECT data FROM jobs WHERE id=?", (value["id"],)).fetchone()[0]
        db.execute("UPDATE episode_status SET data=json_remove(data,'$.guest')")
        db.execute("DELETE FROM studio_migrations WHERE name='guest-review-v1'")
    store = Store(tmp_path)
    assert queue(store,FEED)["total"] == 1
    with store.connection() as db:
        assert db.execute("SELECT data FROM jobs WHERE id=?", (value["id"],)).fetchone()[0] == before
    value["speakers"][0]["not_main"] = True
    store.save_pipeline(value)
    assert queue(store,FEED)["total"] == 0
    with store.connection() as db:
        plan = list(db.execute("EXPLAIN QUERY PLAN SELECT job_id FROM episode_status "
                               "WHERE feed_key=? AND json_type(data,'$.guest')='object'", ("feed",)))
    assert any("episode_status_feed" in row[3] for row in plan)


def test_actual_editor_and_mutation_descriptions_both_include_the_guest_hint(tmp_path):
    from rss2vid_local.reels import describe
    store = Store(tmp_path)
    value = prepared(store)
    with TestClient(create_app(tmp_path,start_worker=False),base_url="http://127.0.0.1:8765") as client:
        response = client.get(f"/api/jobs/{value['id']}?editor=true")
        assert response.status_code == 200,response.text
        assert response.json().get("guest_name_suggestion") == "Christine Boyle"
    assert describe(store,value["id"])["guest_name_suggestion"] == "Christine Boyle"


def test_guest_queue_uses_the_same_episode_job_as_the_library_for_legacy_duplicates(tmp_path):
    from rss2vid_local.guest_review import queue
    from rss2vid_local.library import library
    store = Store(tmp_path)
    value = prepared(store)
    with store.connection() as db:
        duplicate = json.loads(db.execute("SELECT data FROM jobs WHERE id=?", (value["id"],)).fetchone()[0])
        duplicate["id"] = "b"*32
        db.execute("INSERT INTO jobs(id,data) VALUES(?,?)", (duplicate["id"],json.dumps(duplicate)))
    assert library(store,FEED)["episodes"][0]["job_id"] == value["id"]
    result = queue(store,FEED)
    assert result["total"] == 1 and result["items"][0]["job_id"] == value["id"]
