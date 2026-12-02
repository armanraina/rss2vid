import copy

import pytest

from rss2vid_local.models import Cue


def episode(text="Pierre Paulier"):
    return {"title":"Pierre Poilievre and Ken Sim","episode":{
        "title":"Pierre Poilievre and Ken Sim",
        "description":"Canadian Conservative Party leader Pierre Poilievre visits Amritsar.",
        "show_notes":"Ken Sim speaks in Courtenay.",
        "show_description":"Interviews in Vancouver and the Lower Mainland."},
        "cues":[Cue(start_us=1_000_000,end_us=5_000_000,text=text).model_dump()],
        "speakers":[{"name":"Human","confirmed":True}],"speaker_turns":[]}


def test_episode_and_show_description_names_rank_before_generic_title_topics():
    from rss2vid_local.transcript_names import names
    from rss2vid_local.transcript_context import vocabulary
    job=episode()
    terms=names(job)
    assert terms[0]=="Pierre Poilievre"
    assert all(term in terms for term in ("Ken Sim","Amritsar","Courtenay","Vancouver","Lower Mainland"))
    assert "Pierre Poilievre" in vocabulary(job,{})


@pytest.mark.parametrize("before",["Pierre Paulier","Pierre Polyev","Pirapoliev"])
def test_strong_contextual_name_repairs_preserve_clocks_and_voice_choices(before):
    from rss2vid_local.transcript_context import correct_local
    job=episode(before)
    job["asr"]={"vocabulary":"Other decoder hints"}
    original=copy.deepcopy(job)
    changed,_=correct_local(job,[],eligible={job["cues"][0]["id"]})
    assert changed["cues"][0]["text"]=="Pierre Poilievre"
    assert {**changed["cues"][0],"text":before}==original["cues"][0]
    assert changed["speakers"]==original["speakers"]
    assert changed["transcript_corrections"][0]["before"]==before
    assert changed["transcript_corrections"][0]["edits"][0]["source"]=="Description vocabulary"
    assert job==original


@pytest.mark.parametrize("before",["Pierpaula","peer polyevs","polling results","pure water","Canada",
                                   "Vancouvers","Vancouver's","Canadian Conservative Parties",
                                   "being","part","Canadian","Ken's"])
def test_ambiguous_sound_alikes_and_real_words_are_not_guessed(before):
    from rss2vid_local.transcript_context import correct_local
    job=episode(before)
    assert correct_local(job,[],eligible={job["cues"][0]["id"]})[0]["cues"]==job["cues"]


def test_protected_cues_and_terms_missing_from_metadata_are_not_rewritten():
    from rss2vid_local.transcript_context import correct_local
    job=episode()
    assert correct_local(job,[],eligible=set())[0]["cues"]==job["cues"]
    job["episode"]={"description":"An unrelated episode."}
    job["title"]="Other discussion"
    assert correct_local(job,[],eligible={job["cues"][0]["id"]})[0]["cues"]==job["cues"]


def test_two_similar_known_names_and_ambiguous_alternatives_are_not_confused():
    from rss2vid_local.transcript_context import correct_local
    for text in ("Pierre Poilievre","Pierre Poirier","Pierre Polier"):
        job=episode(text)
        job["episode"]["show_notes"]+=" Pierre Poirier also speaks."
        assert correct_local(job,[],eligible={job["cues"][0]["id"]})[0]["cues"]==job["cues"]


def test_fused_name_expansion_does_not_consume_the_following_word():
    from rss2vid_local.transcript_context import correct_local
    job=episode("Kensim in the studio")
    changed,_=correct_local(job,[],eligible={job["cues"][0]["id"]})
    assert changed["cues"][0]["text"]=="Ken Sim in the studio"


def test_country_demonyms_are_not_treated_as_spelling_errors():
    from rss2vid_local.transcript_context import correct_local
    job=episode("I grew up in South India.")
    job["title"]="South Indian struggles"
    job["episode"]["description"]="Discussing South Indian struggles."
    assert correct_local(job,[],eligible={job["cues"][0]["id"]})[0]["cues"]==job["cues"]


def test_parser_and_catalog_retain_description_context_for_existing_jobs(tmp_path):
    from rss2vid_local.intake import parse_feed
    from rss2vid_local.catalog import remember
    from rss2vid_local.store import Store
    feed="https://example.org/feed"
    xml=b"""<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
    <title>Show</title><description>Vancouver and the Lower Mainland</description><item>
    <guid>episode</guid><title>Pierre Poilievre</title><description>Pierre Poilievre visits.</description>
    <content:encoded><![CDATA[<p>Ken Sim in Courtenay.</p>]]></content:encoded>
    <enclosure url="https://example.org/audio.mp3" type="audio/mpeg"/></item></channel></rss>"""
    store=Store(tmp_path)
    job=store.create({"feed":feed,"guid":"episode","url":"https://example.org/audio.mp3","title":"Saved title"})
    remember(store,feed,parse_feed(xml,feed))
    current=store.get(job["id"])
    assert "Lower Mainland" in current["episode"]["show_description"]
    assert "Ken Sim" in current["episode"]["show_notes"]
    assert current["title"]=="Saved title"


def test_optional_proofreading_gets_full_description_names_outside_hint_budget(tmp_path,monkeypatch):
    import json
    from rss2vid_local import transcript_proofreading
    from rss2vid_local.store import Store
    store=Store(tmp_path)
    (tmp_path/"transcription.json").write_text(json.dumps({"copilot_if_available":True}))
    job=episode("Akel")
    job["episode"]["show_notes"]="An interview with Akhil Raina."
    async def request(directory,payload):
        data=json.loads(payload)
        assert data["vocabulary"]=="Other decoder hints"
        assert "Akhil Raina" in data["description_vocabulary"]
        return [{"cue_id":job["cues"][0]["id"],"before":"Akel","after":"Akhil","confidence":.99}]
    monkeypatch.setattr(transcript_proofreading,"_request",request)
    changed,state=transcript_proofreading.proofread(store,job,"Other decoder hints",{job["cues"][0]["id"]})
    assert state["status"]=="complete"
    assert changed["cues"][0]["text"]=="Akhil"
