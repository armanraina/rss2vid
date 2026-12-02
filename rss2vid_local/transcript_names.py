"""Metadata-grounded spelling proposals, independent of the decoder's token budget."""
import re
from difflib import SequenceMatcher
from functools import lru_cache

TITLE_LINKS=frozenset("""talks about promotes proves visits says speaks discusses joins makes
    calls returns welcome versus right live new latest interview interviews stole covets
    seizes cancels takes strips weighs suggests invites elects scores goes gets while
    councillor mayor mayoral candidate professor author former archbishop archibishop renter""".split())
ORDINARY=frozenset("being part party parties polling water indigenous archbishop stats indie".split())
COUNTRY_FORMS=(("canada","canadian"),("india","indian"),("america","american"),
               ("britain","british"),("england","english"),("france","french"),
               ("china","chinese"),("japan","japanese"),("germany","german"),
               ("italy","italian"),("russia","russian"),("australia","australian"))


def names(job):
    from .transcript_context import metadata_text
    episode = job.get("episode", {})
    text = metadata_text({"episode":{k:v for k,v in episode.items() if k != "title"}})
    title = ". ".join(filter(None,(job.get("title", ""),episode.get("title", ""))))
    return _names(text, title)


@lru_cache(maxsize=64)
def _names(text, title):
    from .transcript_context import WORD, STOP
    text=title+". "+text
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
        meaningful = [item for item in run if item[0].casefold() not in STOP|TITLE_LINKS]
        if not meaningful:
            continue
        if 2 <= len(meaningful) <= 4:
            if not any(item[0].casefold() in TITLE_LINKS for item in run):
                phrases.append(" ".join(item[0] for item in meaningful))
        if len(run)>2 or any(item[0].casefold() in TITLE_LINKS for item in run):
            for size in (2,3,4):
                for index in range(len(run)-size+1):
                    section=run[index:index+size]
                    if all(item[0].casefold() not in STOP|TITLE_LINKS for item in section):
                        phrases.append(" ".join(item[0] for item in section))
        for word, _, start in meaningful:
            sentence_start = not text[:start].strip(" .") or bool(re.search(r"[.!?]\s*$", text[:start]))
            if len(meaningful)>1 or not sentence_start or word.casefold() in title_words:
                singles.append(word)
    phrases.sort(key=lambda phrase:phrase.casefold() not in title.casefold())
    singles.sort(key=lambda word:word.casefold() not in title_words)
    result, seen = [], set()
    for word in phrases+singles:
        parts=WORD.findall(word.casefold())
        if len(set(parts))!=len(parts):
            continue
        if len(word)<=80 and word.casefold() not in seen:
            seen.add(word.casefold())
            result.append(word)
        if len(result)>=256:
            break
    return tuple(result)


def _strict_similarity(before, after):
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


def _possessive(value):
    match=re.search(r"['’]s$",value,re.I)
    return (value[:match.start()],match.group()) if match else (value,"")


@lru_cache(maxsize=16384)
def _english_word(word):
    from lemminflect import getAllLemmas
    word=word.casefold().replace("’","'")
    return bool(getAllLemmas(word) or re.fullmatch(r".+(?:n't|'re|'ve|'ll|'m|'d)",word))


@lru_cache(maxsize=16384)
def _score(before,after):
    from .transcript_context import WORD,STOP,_sound
    old,new=WORD.findall(before),WORD.findall(after)
    if not old or not new or any(word.casefold() in STOP|ORDINARY for word in old):
        return 0
    a,b="".join(old).casefold(),"".join(new).casefold()
    if not a or not b or a[0]!=b[0] or min(len(a),len(b))/max(len(a),len(b))<.45:
        return 0
    if a==b:
        return 1 if before.casefold()!=after.casefold() else 0
    if a in {word for pair in COUNTRY_FORMS for word in pair}:
        return 0
    if all(_english_word(word) for word in old):
        return 0
    if len(new)>1 and all(_english_word(word) for word in new):
        return 0
    if (len(new)>1 and new[0].casefold() in {word for pair in COUNTRY_FORMS for word in pair}
            and _english_word(new[-1])):
        return 0
    if a==b+"s" or b==a+"s":
        return 0  # An already correctly spelled plural is not a missing apostrophe.
    if any({a,b}==set(pair) for pair in COUNTRY_FORMS):
        return 0
    for left,right in zip(old,new):
        left,right=left.casefold(),right.casefold()
        if (any(left==right+suffix or right==left+suffix for suffix in ("n","an","ian","i","is","iya","a","ite","ites"))
                or left.endswith("ies") and right==left[:-3]+"y"
                or right.endswith("ies") and left==right[:-3]+"y"):
            return 0
    strict=_strict_similarity(before,after)
    if strict:
        return strict
    def close(left,right,maximum,minimum,*,initial=True):
        if min(len(left),len(right))<3 or initial and left[0].casefold()!=right[0].casefold():
            return False
        x,y=_sound(left)[0],_sound(right)[0]
        if not initial:
            x,y=x[1:],y[1:]
        distance=sum(max(b-a,d-c) for kind,a,b,c,d in
                     SequenceMatcher(None,x,y,autojunk=False).get_opcodes() if kind!="equal")
        if len(x)==len(y):
            distance=min(distance,sum(left!=right for left,right in zip(x,y)))
        return distance<=maximum and SequenceMatcher(None,left.casefold(),right.casefold(),autojunk=False).ratio()>=minimum
    spelling=SequenceMatcher(None,a,b,autojunk=False).ratio()
    if len(new)==1:
        if min(len(a),len(b))<5 or not close(a,b,0 if len(old)>1 else 1,.72 if len(old)>1 else .6):
            return 0
        return spelling
    if (len(new)!=2 or new[0].casefold() in {word for pair in COUNTRY_FORMS for word in pair}
            or min(len(new[0]),len(new[1]))<5 or spelling<.5):
        return 0
    return spelling if any(close(a[:index],new[0],0,.5) and
                           (len(a[index:])>=5 and close(a[index:],new[1],2,.28)
                            or close(a[index:],new[1],1,.6,initial=False))
                           for index in range(3,len(a)-2)) else 0


def replacement(before,term):
    from .transcript_context import WORD
    base,suffix=_possessive(before)
    old,new=WORD.findall(base),WORD.findall(term)
    if (not old or not new or "".join(old).casefold()=="".join(new).casefold()+"s"
            or new[-1].casefold().endswith("y") and old[-1].casefold()==new[-1][:-1].casefold()+"ies"):
        return 0,term
    options=[(_score(base,term),suffix)]
    if not suffix and base.casefold().endswith("s") and not _english_word(old[-1]):
        options.append((_score(base[:-1],term),"'s"))
    score,ending=max(options)
    return (score,term+ending) if score else (0,term)


def similarity(before,after):
    return replacement(before,_possessive(after)[0])[0]


def _own_terms(job):
    from .transcript_context import WORD,metadata_text
    own=metadata_text({**job,"episode":{k:v for k,v in job.get("episode",{}).items() if k!="show_description"}})
    return _anchored(own,names(job))


@lru_cache(maxsize=64)
def _anchored(own,terms):
    from .transcript_context import WORD
    text=" "+" ".join(WORD.findall(own)).casefold()+" "
    return tuple(term for term in terms if " "+term.casefold()+" " in text)


def _alternatives(job,before,after,score):
    from .transcript_context import WORD
    selected=set(word.casefold() for word in WORD.findall(after))
    result=[]
    for term in _own_terms(job):
        tokens=set(word.casefold() for word in WORD.findall(term))
        if tokens<=selected or selected<=tokens:
            continue  # Full names and their surnames are one entity, not competing candidates.
        if any(selected|tokens<=set(word.casefold() for word in WORD.findall(full))
               for full in _own_terms(job) if " " in full):
            continue
        other=similarity(before,term)
        if other and abs(score-other)<.15:
            result.append(term)
    return result


def _retains_known_words(job,before,after):
    from .transcript_context import WORD
    known={term.casefold() for term in names(job) if len(WORD.findall(term))==1}
    old=[_possessive(word)[0].casefold() for word in WORD.findall(before)]
    new=[word.casefold() for word in WORD.findall(_possessive(after)[0])]
    if len(old)>len(new) and any(old[index:index+len(new)]==new for index in range(len(old)-len(new)+1)):
        return False
    return set(old)&known<=set(new)


def _single_name_evidence(job,before,after):
    from .transcript_context import WORD,_sound
    target=WORD.findall(_possessive(after)[0])
    source="".join(WORD.findall(_possessive(before)[0])).casefold()
    if len(target)!=1 or source==target[0].casefold():
        return True
    target=target[0]
    if (_sound(source)[0]==_sound(target)[0] and
            SequenceMatcher(None,source,target.casefold(),autojunk=False).ratio()>=.72):
        return True
    if (source[:3]==target[:3].casefold() and not _english_word(target) and
            SequenceMatcher(None,source,target.casefold(),autojunk=False).ratio()>=.85):
        return True
    # French -vre names can lose the written terminal "re" in phonetic ASR spellings.
    return (target.casefold().endswith("vre") and _sound(source)[0]==_sound(target[:-2])[0]
            and SequenceMatcher(None,source,target.casefold(),autojunk=False).ratio()>=.6)


def safe_change(job, before, after):
    base,_=_possessive(after)
    same_letters = before.casefold().replace(" ","")==after.casefold().replace(" ","")
    score,expected=replacement(before,base)
    if not (base in names(job) and after==expected and score and (same_letters or base in _own_terms(job))
            and _retains_known_words(job,before,after) and _single_name_evidence(job,before,after)):
        return False
    return not _alternatives(job,before,base,score)


def decisions(job,eligible):
    from .transcript_context import WORD
    canonical = {term.casefold() for term in names(job)}
    terms = names(job)
    own_terms=_own_terms(job)
    result,unresolved,seen = [],[],set()
    for cue in job.get("cues", []):
        if cue["id"] not in eligible:
            continue
        words = list(WORD.finditer(cue["text"]))
        candidates = {}
        for term in terms:
            count = len(WORD.findall(term))
            for index in range(len(words)):
                for size in range(1,min(4,count+1)+1):
                    if index+size>len(words):
                        continue
                    start, end = words[index].start(), words[index+size-1].end()
                    before = cue["text"][start:end]
                    if before[0].casefold()!=term[0].casefold():
                        continue
                    core,_=_possessive(before)
                    if (core.casefold() in canonical or len(before)>100 or re.search(r"[.!?;:\n]",before)
                            or any(not cue["text"][a.end():b.start()].isspace() for a,b in
                                   zip(words[index:index+size],words[index+1:index+size]))
                            or any(" "+name+" " in " "+core.casefold()+" " for name in canonical if " " in name)):
                        continue
                    score,after=replacement(before,term)
                    if (score and (term in own_terms or before.casefold().replace(" ","")==after.casefold().replace(" ",""))
                            and _retains_known_words(job,before,after) and _single_name_evidence(job,before,after)):
                        candidates.setdefault((start,end,before),[]).append((score+.15*(count>1),after))
        chosen = []
        for (start,end,before), matches in sorted(candidates.items(),
                                                  key=lambda item:-max(m[0] for m in item[1])):
            matches.sort(reverse=True)
            if any(start<b and end>a for a,b in chosen):
                continue
            if not safe_change(job,before,matches[0][1]):
                base=_possessive(matches[0][1])[0]
                score=similarity(before,base)
                alternatives=_alternatives(job,before,base,score)
                if alternatives:
                    chosen.append((start,end))
                    unresolved.append({"cue_id":cue["id"],"before":before,
                        "suggestions":list(dict.fromkeys([matches[0][1],*alternatives])),
                        "reason":"Similar to different names in this episode’s title or description."})
                continue
            chosen.append((start,end))
            key=cue["id"],before,matches[0][1]
            if key not in seen:
                seen.add(key)
                result.append({"cue_id":cue["id"],"before":before,"after":matches[0][1],"confidence":1})
    return result,unresolved


def proposals(job,eligible):
    return decisions(job,eligible)[0]
