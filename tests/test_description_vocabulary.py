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


@pytest.mark.parametrize("before",["Pierre Paulier","Pierre Polyev","Pirapoliev","Pierpaula",
                                  "peer poly ev","peer polyev","pure Paliyev"])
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


@pytest.mark.parametrize("before",["polling results","pure water","Canada",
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


def test_genuinely_competing_names_return_one_explicit_review_item_not_overlapping_guesses():
    from rss2vid_local.transcript_context import correct_local
    job=episode("Pierre Polier")
    job["episode"]["show_notes"]+=" Pierre Poirier also speaks."
    changed,review=correct_local(job,[],eligible={job["cues"][0]["id"]})
    assert changed["cues"]==job["cues"]
    assert len(review)==1
    assert set(review[0]["suggestions"])=={"Pierre Poilievre","Pierre Poirier"}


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


@pytest.mark.parametrize("before,after",[
    ("Pierpaula's brand","Pierre Poilievre's brand"),
    ("peer polyevs embrace","Pierre Poilievre's embrace"),
    ("peer poly ev's campaign","Pierre Poilievre's campaign"),
    ("Pierre Paulier’s plan","Pierre Poilievre’s plan"),
    ("Polyev's campaign","Poilievre's campaign"),
])
def test_episode_backed_names_preserve_possessives_and_repair_split_words(before,after):
    from rss2vid_local.transcript_context import correct_local
    job=episode(before)
    changed,_=correct_local(job,[],eligible={job["cues"][0]["id"]})
    assert changed["cues"][0]["text"]==after
    assert {**changed["cues"][0],"text":before}==job["cues"][0]


def test_description_only_and_title_only_names_are_authoritative_context():
    from rss2vid_local.transcript_context import correct_local
    for own in ("title","description"):
        job=episode("peer polyevs campaign")
        job["episode"]={"title":"A conversation","description":""}
        job["title"]="A conversation"
        job["episode"][own]="Pierre Poilievre Talks About Canadian Politics"
        changed,_=correct_local(job,[],eligible={job["cues"][0]["id"]})
        assert changed["cues"][0]["text"]=="Pierre Poilievre's campaign"


def test_common_words_are_not_mistaken_for_a_single_metadata_name():
    from rss2vid_local.transcript_context import correct_local
    job=episode("Being a part of the team is good.")
    job["title"]="Boeing workers"
    job["episode"]={"description":"Discussing Boeing and the Conservative Party."}
    assert correct_local(job,[],eligible={job["cues"][0]["id"]})[0]["cues"]==job["cues"]


def test_title_cased_topics_do_not_turn_ordinary_speech_into_names():
    from rss2vid_local.transcript_context import correct_local
    job=episode("They're really conservative. An election candidate for council in Canada.")
    job["title"]="Theory Railway Conservatives Elections Candidates Councillor Canada Alone"
    job["episode"]={"description":"Theory. Railway. Conservatives. Elections. Candidates. Councillor. Canada Alone."}
    assert correct_local(job,[],eligible={job["cues"][0]["id"]})[0]["cues"]==job["cues"]


def test_repeated_episode_backed_name_is_corrected_once_with_reversible_cue_history():
    from rss2vid_local.transcript_context import correct_local
    job=episode("Polyev's campaign and Polyev's policy.")
    changed,rejected=correct_local(job,[],eligible={job["cues"][0]["id"]})
    assert changed["cues"][0]["text"]=="Poilievre's campaign and Poilievre's policy."
    assert not rejected
    assert len(changed["transcript_corrections"])==1


def test_full_name_is_selected_inside_a_sentence_not_only_at_the_start():
    from rss2vid_local.transcript_context import correct_local
    job=episode("We heard from Lindsey Shepards campaign.")
    job["episode"]["show_notes"]+=" Lindsay Shepherd comments."
    changed,_=correct_local(job,[],eligible={job["cues"][0]["id"]})
    assert changed["cues"][0]["text"]=="We heard from Lindsay Shepherd's campaign."


@pytest.mark.parametrize("surname",["Wong","Vong","Fong"])
def test_distinctive_given_name_supports_short_split_surname_spellings(surname):
    from rss2vid_local.transcript_context import correct_local
    job=episode(f"We spoke with Russell {surname}.")
    job["title"]="Housing with Russil Wvong"
    job["episode"]={"description":"Russil Wvong discusses housing."}
    changed,_=correct_local(job,[],eligible={job["cues"][0]["id"]})
    assert changed["cues"][0]["text"]=="We spoke with Russil Wvong."


def test_high_agreement_given_name_can_repair_one_missing_final_letter():
    from rss2vid_local.transcript_context import correct_local
    job=episode("We heard from Arvin Kejriwal.")
    job["episode"]={"description":"Arvind Kejriwal discusses the election."}
    changed,_=correct_local(job,[],eligible={job["cues"][0]["id"]})
    assert changed["cues"][0]["text"]=="We heard from Arvind Kejriwal."

@pytest.mark.parametrize("text",["Vancouver has housing.", "Canada needs strong leadership.",
                                "Michael Maw is speaking.", "We ate chorizo taquitos.",
                                "University Hill is nearby."])
def test_name_matching_never_consumes_valid_names_or_unrelated_food(text):
    from rss2vid_local.transcript_context import correct_local
    job=episode(text)
    job["episode"]["show_notes"]+=" Michael Ma visits University Hill Secondary. TikTok."
    assert correct_local(job,[],eligible={job["cues"][0]["id"]})[0]["cues"]==job["cues"]


def test_title_predicates_roles_and_other_valid_names_are_not_name_corrections():
    from rss2vid_local.transcript_context import correct_local
    text="Archbishop. Carney. America. Palestinian. Indigenous. Vancouverites. Canada needs powerholders."
    job=episode(text)
    job["title"]="Canada Alone and Political Science with Cameron Maxwell"
    job["episode"]={"description":"Archibishop discusses Africa, Palestinians and Indian politics. Vancouver and Power Literacy."}
    assert correct_local(job,[],eligible={job["cues"][0]["id"]})[0]["cues"]==job["cues"]


def test_slogans_and_role_phrases_do_not_override_valid_speech():
    from rss2vid_local.transcript_context import correct_local
    job=episode("We make Canada stronger. People in Vancouver right now.")
    job["episode"]={"description":"Canada Strong. Vancouver Renter Office."}
    assert correct_local(job,[],eligible={job["cues"][0]["id"]})[0]["cues"]==job["cues"]


def test_common_words_cannot_become_names_by_dropping_their_last_s():
    from rss2vid_local.transcript_context import correct_local
    job=episode("The status and stats on indie music.")
    job["episode"]={"description":"The United States and India."}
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
