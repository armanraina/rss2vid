"""Metadata-grounded spelling proposals, independent of the decoder's token budget."""
import re
from difflib import SequenceMatcher
from functools import lru_cache


def names(job):
    from .transcript_context import metadata_text
    episode = job.get("episode", {})
    text = metadata_text({"episode":{k:v for k,v in episode.items() if k != "title"}})
    title = job.get("title", "")+" "+episode.get("title", "")
    return _names(text, title)


@lru_cache(maxsize=64)
def _names(text, title):
    from .transcript_context import WORD, STOP
    tokens = list(WORD.finditer(text))
    runs, run = [], []
    for token in tokens:
        word = re.sub(r"['’]s$", "", token.group())
        adjacent = not run or text[run[-1][1]:token.start()].isspace()
        if not word[0].isupper() or not adjacent:
            if run:
                runs.append(run)
                run = []
        if word[0].isupper():
            run.append((word, token.end(), token.start()))
    if run:
        runs.append(run)
    phrases, singles = [], []
    title_words = {word.casefold() for word in WORD.findall(title)}
    for run in runs:
        meaningful = [item for item in run if item[0].casefold() not in STOP]
        if not meaningful:
            continue
        if 2 <= len(meaningful) <= 4:
            phrases.append(" ".join(item[0] for item in meaningful))
        for word, _, start in meaningful:
            sentence_start = not text[:start].strip(" .") or bool(re.search(r"[.!?]\s*$", text[:start]))
            if len(meaningful)>1 or not sentence_start or word.casefold() in title_words:
                singles.append(word)
    phrases.sort(key=lambda phrase:phrase.casefold() not in title.casefold())
    singles.sort(key=lambda word:word.casefold() not in title_words)
    result, seen = [], set()
    for word in phrases+singles:
        if len(word)<=80 and word.casefold() not in seen:
            seen.add(word.casefold())
            result.append(word)
        if len(result)>=256:
            break
    return tuple(result)


def similarity(before, after):
    from .transcript_context import WORD, STOP, _sound
    old, new = WORD.findall(before), WORD.findall(after)
    if len(new)<2 or len(old) not in (1,len(new)):
        return 0
    a, b = before.casefold().replace(" ", ""), after.casefold().replace(" ", "")
    if before.casefold()==after.casefold() or not a or not b or a[0]!=b[0]:
        return 0
    if a==b:
        return 1
    if min(len(new[0]),len(new[-1]))<5:
        return 0
    if any(a==b+suffix or b==a+suffix for suffix in ("s","es","'s","’s")):
        return 0
    for left, right in zip((word.casefold() for word in old),(word.casefold() for word in new)):
        if (any(left==right+suffix or right==left+suffix for suffix in ("s","es","'s","’s","n","an","ian","i"))
                or left.endswith("ies") and right==left[:-3]+"y"
                or right.endswith("ies") and left==right[:-3]+"y"):
            return 0
    score = SequenceMatcher(None,a,b,autojunk=False).ratio()
    if score<.72:
        return 0

    def close(left, right, *, exact_sound=False):
        x, y = _sound(left)[0], _sound(right)[0]
        distance = sum(max(b-a,d-c) for kind,a,b,c,d in
                       SequenceMatcher(None,x,y,autojunk=False).get_opcodes() if kind!="equal")
        return (left[0].casefold()==right[0].casefold() and min(len(left),len(right))>=3
                and SequenceMatcher(None,left.casefold(),right.casefold(),autojunk=False).ratio()>=.6
                and distance<=(0 if exact_sound else 1))

    if len(old)==len(new):
        changed = [(left,right) for left,right in zip(old,new) if left.casefold()!=right.casefold()]
        if len(changed)!=1 or changed[0][0].casefold() in STOP:
            return 0
        return score if close(*changed[0]) else 0
    if len(new)!=2:
        return 0
    return score if any(close(old[0][:i],new[0],exact_sound=True) and close(old[0][i:],new[1])
                        for i in range(3,len(old[0])-2)) else 0


def safe_change(job, before, after):
    from .transcript_context import WORD
    terms = names(job)
    title = job.get("title","")+" "+job.get("episode",{}).get("title","")
    title_words = {word.casefold() for word in WORD.findall(title)}
    same_letters = before.casefold().replace(" ","")==after.casefold().replace(" ","")
    score = similarity(before,after)
    if not (after in terms and score and (same_letters or WORD.findall(after)[-1].casefold() in title_words)):
        return False
    alternatives = [term for term in terms if term!=after and " " in term
                    and WORD.findall(term)[0].casefold()==WORD.findall(after)[0].casefold()]
    return not any(SequenceMatcher(None,before.casefold(),term.casefold(),autojunk=False).ratio()>=score-.15
                   for term in alternatives)


def proposals(job, eligible):
    from .transcript_context import WORD
    canonical = {term.casefold() for term in names(job)}
    terms = [term for term in names(job) if len(WORD.findall(term))>=2]
    result = []
    for cue in job.get("cues", []):
        if cue["id"] not in eligible:
            continue
        words = list(WORD.finditer(cue["text"]))
        candidates = {}
        for term in terms:
            count = len(WORD.findall(term))
            for index in range(len(words)):
                for size in {1,count}:
                    if index+size>len(words):
                        continue
                    start, end = words[index].start(), words[index+size-1].end()
                    before = cue["text"][start:end]
                    if before.casefold() in canonical or len(before)>100 or re.search(r"[.!?;:\n]",before):
                        continue
                    score = similarity(before,term)
                    if score and safe_change(job,before,term):
                        candidates.setdefault((start,end,before),[]).append((score,term))
        chosen = []
        for (start,end,before), matches in sorted(candidates.items(),
                                                  key=lambda item:-max(m[0] for m in item[1])):
            matches.sort(reverse=True)
            if (len(matches)>1 and matches[0][0]-matches[1][0]<.15
                    or any(start<b and end>a for a,b in chosen)):
                continue
            chosen.append((start,end))
            result.append({"cue_id":cue["id"],"before":before,"after":matches[0][1],"confidence":1})
    return result
