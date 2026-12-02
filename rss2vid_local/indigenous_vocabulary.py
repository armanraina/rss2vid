"""Sourced BC terminology, not translations or claims about a speaker's identity."""
import re
import unicodedata

MUSQUEAM = "https://www.musqueam.bc.ca/departments/community-services/language/"
SQUAMISH = "https://www.squamish.net/about-our-nation/our-language/"
TWN = "https://twnation.ca/culture-language/"
FPCC = ("https://maps.fpcc.ca/languages/hul%E2%80%99q%E2%80%99umi%E2%80%99num%E2%80%99-"
        "halq%E2%80%99em%C3%A9ylem-h%C9%99n%CC%93q%CC%93%C9%99min%CC%93%C9%99m%CC%93/details")
BC = "https://en.wikipedia.org/wiki/First_Nations_in_British_Columbia"
LANGUAGE = "hən̓q̓əmin̓əm̓"
ENTRIES = (
    (LANGUAGE, MUSQUEAM), ("Halkomelem", "https://en.wikipedia.org/wiki/Halkomelem"),
    ("Musqueam", MUSQUEAM), ("Squamish", SQUAMISH), ("Tsleil-Waututh", TWN),
    ("Stó:lō", "https://www.stolonation.bc.ca/"), ("Wetʼsuwetʼen", BC),
    ("Haida", BC), ("Nisga'a", BC), ("Tsilhqotʼin", "https://en.wikipedia.org/wiki/Tsilhqot%27in"),
    ("Cowichan", FPCC), ("Coast Salish", BC), ("Tsawwassen", FPCC),
    ("Kwantlen", FPCC), ("Kwikwetlem", FPCC), ("Katzie", FPCC), ("Semiahmoo", BC),
    ("xʷməθkʷəy̓əm", MUSQUEAM), ("Sḵwx̱wú7mesh", SQUAMISH),
    ("Sḵwx̱wú7mesh sníchim", SQUAMISH), ("səlilwətaɬ", TWN),
    ("Hul’q’umi’num’", FPCC), ("Halq’eméylem", FPCC),
)

# Observed ASR errors, not alternate names to translate or globally normalize.
LANGUAGE_ERRORS = (
    "henqemiem", "Hunqmeena", "Hunqmini", "Hukmina", "Hankamino", "Hankamina", "Hankamunim", "Hankemenem",
    "Hank-Amenian", "Hunkmen", "Hong Kong Minim", "Hunk community", "hand community",
)


def key(text):
    return unicodedata.normalize("NFC", text).casefold().translate(
        str.maketrans({"’":"'", "ʼ":"'", "ʻ":"'"}))


def relevant(context):
    folded = key(context)
    matched = [term for term, _ in ENTRIES if key(term) in folded]
    errors = any(key(term) in folded for term in LANGUAGE_ERRORS)
    regional = bool(matched or errors or re.search(
        r"\b(?:vancouver|ubc|british columbia|canada|canadian|indigenous)\b", folded))
    return ([LANGUAGE] if errors else [])+matched, [term for term, _ in ENTRIES] if regional else []


def language_change(before, after, context):
    suffix = "-speaking" if after.endswith("-speaking") else ""
    if after != LANGUAGE+suffix or suffix and not before.casefold().endswith(suffix):
        return False
    word = before[:-len(suffix)] if suffix else before
    if key(word) not in {key(term) for term in LANGUAGE_ERRORS}:
        return False
    return bool(re.search(r"\b(?:musqueam|halkomelem|downriver)\b", context, re.I)
                and re.search(r"\b(?:speaking|language|dialect)\b", context, re.I))


def proposals(job):
    result = []
    for cue in job.get("cues", []):
        for error in LANGUAGE_ERRORS:
            pattern = r"(?<![\w\u0300-\u036f])"+re.escape(error)+r"(?![\w\u0300-\u036f])"
            for match in re.finditer(pattern, cue["text"], re.I):
                result.append({"cue_id":cue["id"], "before":match.group(), "after":LANGUAGE, "confidence":.99})
    return result
