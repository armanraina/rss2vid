import unicodedata
from copy import deepcopy

import pytest

from rss2vid_local.models import Cue
from rss2vid_local.transcript_context import correct, vocabulary

LANGUAGE = "hən̓q̓əmin̓əm̓"


def job(text):
    return {"title":"Vancouver politics","episode":{"feed":"https://example.org/feed"},
            "cues":[Cue(start_us=40_000_000,end_us=52_000_000,text=text).model_dump()],
            "speakers":[{"name":"Human choice","confirmed":True}],"speaker_turns":[],
            "history":[],"transcript_revision":2,"revision":3}


def test_vocab_preserves_native_orthography_and_relevance_without_displacing_hosts():
    value=job("The Musqueam language is henqemiem.")
    value["title"]="Halkomelem and Sḵwx̱wú7mesh sníchim"
    profile={"people":[{"name":"Akhil","rights_confirmed":True}],
             "transcription_words":["xʷməθkʷəy̓əm","səl̓ilw̓ətaʔɬ"]}
    hints=vocabulary(value,profile)
    assert hints.startswith("Akhil, Human choice")
    assert all(term in hints for term in (LANGUAGE,"Sḵwx̱wú7mesh sníchim","xʷməθkʷəy̓əm","səl̓ilw̓ətaʔɬ"))
    assert len(hints.encode("utf-8"))<=512 and len(hints.split(", "))<=48
    assert unicodedata.normalize("NFC",LANGUAGE)==LANGUAGE


def test_recurring_show_land_acknowledgement_is_hinted_even_for_nonregional_episode_topics():
    from rss2vid_local.audio import SHOW_FEED
    assert LANGUAGE in vocabulary({"title":"Qatar and AI","episode":{"feed":SHOW_FEED}}, {})
    assert LANGUAGE not in vocabulary({"title":"Qatar and AI","episode":{"feed":"https://other.test/rss"}}, {})


def test_model_token_budget_preserves_whole_unicode_terms_and_room_for_rolling_history():
    from rss2vid_local.transcript_context import fit_vocabulary
    encode=lambda text:list(text.encode("utf-8"))
    hints=f"Akhil, {LANGUAGE}, "+", ".join(["Sḵwx̱wú7mesh sníchim","Musqueam"]*20)
    fitted=fit_vocabulary(hints,encode)
    assert LANGUAGE in fitted
    assert len(encode(" "+fitted))<=64
    assert all(term in hints.split(", ") for term in fitted.split(", "))
    assert 1+223+len(encode(" "+fitted))+4+150<448


def test_current_hosts_and_context_terms_precede_unrelated_guests_in_a_limited_model_prompt():
    value=job("The Hunqmeena-speaking Musqueam people.")
    profile={"people":[{"name":"An old guest with a long name","rights_confirmed":True},
                       {"name":"Akhil","rights_confirmed":True,"recurring_host":True}]}
    hints=vocabulary(value,profile)
    assert hints.startswith("Akhil, Human choice")
    assert hints.index(LANGUAGE)<hints.index("An old guest with a long name")


@pytest.mark.parametrize("before",["Hunqmeena","Hunqmini","Hukmina","Hankamino","henqemiem","Hong Kong Minim","Hunk community"])
def test_contextual_language_correction_is_visible_reversible_and_keeps_cue_clock(before):
    from rss2vid_local.transcript_context import correct_local
    value=job(f"Unceded territories of the {before}-speaking Musqueam people.")
    previous=deepcopy(value)
    result,rejected=correct_local(value,[],eligible={value["cues"][0]["id"]},known={LANGUAGE})
    assert not rejected
    assert result["cues"][0]["text"]==f"Unceded territories of the {LANGUAGE}-speaking Musqueam people."
    assert {**result["cues"][0],"text":previous["cues"][0]["text"]}==previous["cues"][0]
    assert result["speakers"]==previous["speakers"] and value==previous
    assert result["transcript_corrections"][0]["before"]==previous["cues"][0]["text"]
    assert result["transcript_corrections"][0]["edits"][0]["source"]=="Local vocabulary"


@pytest.mark.parametrize("text",[
    "I visited Hong Kong Minim last week.",
    "The Musqueam people visited Hong Kong Minim.",
    "The Hul'q'umi'num' language is related to Musqueam.",
    "The language is important to Musqueam people.",
    "Hankamino is the person I named.",
])
def test_local_vocabulary_never_translates_other_names_or_guesses_without_context(text):
    from rss2vid_local.transcript_context import correct_local
    value=job(text)
    result,_=correct_local(value,[],eligible={value["cues"][0]["id"]},known={LANGUAGE})
    assert result==value


def test_manual_text_and_undone_corrections_remain_protected():
    from rss2vid_local.transcript_context import correct_local
    value=job("The Hunqmeena-speaking Musqueam people.")
    result,_=correct_local(value,[],eligible=set(),known={LANGUAGE})
    assert result==value


def test_external_unicode_correction_still_needs_exact_curated_alias_and_context():
    value=job("The Hunqmeena-speaking Musqueam people.")
    proposal={"cue_id":value["cues"][0]["id"],"before":"Hunqmeena","after":LANGUAGE,"confidence":.99}
    result,rejected=correct(value,[proposal],eligible={value["cues"][0]["id"]},
                            known={LANGUAGE},source="GitHub Copilot")
    assert not rejected and LANGUAGE in result["cues"][0]["text"]
    proposal["before"]="Musqueam"
    result,rejected=correct(value,[proposal],eligible={value["cues"][0]["id"]},
                            known={LANGUAGE},source="GitHub Copilot")
    assert rejected and result["cues"]==value["cues"]


def test_every_curated_spelling_has_a_source_and_both_caption_fonts_cover_it():
    from fontTools.ttLib import TTFont
    from rss2vid_local.indigenous_vocabulary import ENTRIES
    from rss2vid_local.media import FONT
    required=set(" ".join(term for term,_ in ENTRIES)+"səl̓ilw̓ətaʔɬ")
    assert all(source.startswith("https://") for _,source in ENTRIES)
    for path in (FONT,FONT.with_name("NotoSerif-Regular.ttf")):
        with TTFont(path) as font:
            missing=required-{chr(code) for code in font.getBestCmap()}
        assert not missing,(path.name,missing)


def test_custom_words_roundtrip_unicode_and_check_the_show_revision(tmp_path):
    from fastapi.testclient import TestClient
    from rss2vid_local.api import create_app
    origin="http://127.0.0.1:8765"
    feed="https://example.org/feed"
    with TestClient(create_app(tmp_path,start_worker=False),base_url=origin,headers={"Origin":origin}) as client:
        profile=client.get("/api/show-profile",params={"feed":feed}).json()
        terms=[LANGUAGE,"Sḵwx̱wú7mesh sníchim","səl̓ilw̓ətaʔɬ"]
        response=client.post("/api/show-profile/words",json={"feed":feed,"revision":profile["revision"],"terms":terms})
        assert response.status_code==200,response.text
        assert response.json()["transcription_words"]==terms
        assert response.json()["transcription_words_revision"]==1
        assert client.get("/api/show-profile",params={"feed":feed}).json()["transcription_words"]==terms
        assert client.post("/api/show-profile/words",json={"feed":feed,"revision":0,"terms":[]}).status_code==409
        assert client.post("/api/show-profile/words",json={"feed":feed,"revision":1,"terms":["https://bad.test"]}).status_code==400


def test_unicode_survives_storage_editor_json_and_all_caption_files(tmp_path):
    from fastapi.testclient import TestClient
    from rss2vid_local.api import create_app
    from rss2vid_local.media import write_captions
    from rss2vid_local.store import Store
    store=Store(tmp_path)
    value=store.create({"feed":"https://example.org/feed","guid":"one","title":"Language",
                        "url":"https://example.org/audio.mp3"})
    text=f"{LANGUAGE}, xʷməθkʷəy̓əm, Sḵwx̱wú7mesh sníchim and səl̓ilw̓ətaʔɬ."
    value.update(cues=[Cue(start_us=0,end_us=8_000_000,text=text).model_dump()],duration_us=8_000_000)
    store.save_pipeline(value)
    assert store.get(value["id"])["cues"][0]["text"]==text
    origin="http://127.0.0.1:8765"
    with TestClient(create_app(tmp_path,start_worker=False),base_url=origin) as client:
        assert client.get(f"/api/jobs/{value['id']}?editor=true").json()["cues"][0]["text"]==text
    write_captions(store.job_dir(value["id"]),value["cues"],1920,1080,38)
    for name in ("captions.srt","captions.ass","captions.vtt","transcript.json"):
        assert text in (store.job_dir(value["id"])/name).read_text(encoding="utf-8")


def test_changed_custom_words_make_an_already_refreshed_draft_due_without_changing_it(tmp_path):
    import json
    from rss2vid_local.profiles import set_transcription_words
    from rss2vid_local.transcript_context import POLICY
    from rss2vid_local.transcript_refresh import reconcile
    from test_transcript_context import _stored
    store,value=_stored(tmp_path)
    value["transcript_refresh"]={"policy":POLICY,"source_hash":value["source_hash"],
                                  "vocabulary_revision":0}
    store.save_pipeline(value)
    before=store.get(value["id"])
    (tmp_path/"transcription.json").write_text(json.dumps({"refresh_existing":True}))
    assert reconcile(store) is None
    set_transcription_words(store,value["episode"]["feed"],0,[LANGUAGE])
    assert store.get(value["id"])==before
    task=reconcile(store)
    assert task and reconcile(store) is None
    store.finish(task,"failed","An actual error")
    assert reconcile(store) is None


def test_native_orthography_survives_youtube_metadata_and_chapter_escaping():
    import json
    from rss2vid_local.edit_timeline import chapter_metadata
    from rss2vid_local.youtube import UploadDetails
    text=f"{LANGUAGE} and Sḵwx̱wú7mesh sníchim"
    details=UploadDetails(channel_id="channel",title=text,description=text,made_for_kids=False)
    assert json.loads(details.model_dump_json())["description"]==text
    metadata=chapter_metadata([{"start_time":"0","end_time":"10","tags":{"title":text}}],[(0,10_000_000)])
    assert "title="+text+"\n" in metadata


def test_nfd_custom_words_are_accepted_without_compatibility_character_loss(tmp_path):
    from rss2vid_local.profiles import set_transcription_words
    from rss2vid_local.store import Store
    text="Sḵwx̱wú7mesh sníchim"
    value=set_transcription_words(Store(tmp_path),"https://example.org/feed",0,[unicodedata.normalize("NFD",text)])
    assert value["transcription_words"]==[text]


def test_neighbouring_cue_supplies_language_context_without_changing_either_cue_clock():
    from rss2vid_local.transcript_context import correct_local
    value=job("The Hunqmeena-speaking")
    value["cues"].append(Cue(start_us=52_000_000,end_us=54_000_000,text="Musqueam people.").model_dump())
    result,_=correct_local(value,[],eligible={value["cues"][0]["id"]},known={LANGUAGE})
    assert LANGUAGE in result["cues"][0]["text"] and result["cues"][1]==value["cues"][1]


def test_initial_transcription_uses_the_same_visible_context_correction(tmp_path,monkeypatch):
    from rss2vid_local import pipeline
    from rss2vid_local.transcript_context import POLICY
    from test_transcript_context import _stored
    store,value=_stored(tmp_path)
    value["cues"]=[]
    cue=Cue(start_us=0,end_us=8_000_000,text="The Hukmina-speaking Musqueam people.").model_dump()
    monkeypatch.setattr(pipeline,"recognize",lambda *a,**kw:{
        "cues":[cue],"segments":[],"asr":{"raw":"new.json","vocabulary":LANGUAGE,"context_policy":POLICY}})
    pipeline.transcribe(store,value,lambda *_:None)
    after=store.get(value["id"])
    assert after["cues"][0]["text"]==f"The {LANGUAGE}-speaking Musqueam people."
    assert after["transcript_corrections"][-1]["edits"][0]["source"]=="Local vocabulary"
