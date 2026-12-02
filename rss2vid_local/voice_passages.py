"""Reversible gap decisions, separate from the raw turns used as voice evidence."""
import copy
from bisect import bisect_left, bisect_right

from .models import Speaker, digest

POLICY = "timeline-gaps-v1"
NEAR_US = 1_500_000
SHORT_US = 6_300_000


def context(job):
    return digest([job.get("source_hash"), job.get("duration_us"),
                   job.get("speaker_turns", []),
                   [(c.get("id"), c["start_us"], c["end_us"], c.get("speaker_override", False),
                     c.get("speaker_id") if c.get("speaker_override") else None)
                    for c in job.get("cues", [])]])


def active_items(job):
    state = job.get("voice_passages", {})
    if not state or state.get("context") != context(job):
        return []
    groups = {g["id"] for g in job.get("speakers", [])}
    return [item for item in state.get("items", [])
            if all(p["speaker_id"] in groups for p in item["parts"])]


def effective_turns(job):
    from .readiness import _union, _uncovered
    items = active_items(job)
    if not items:
        return job.get("speaker_turns", [])
    groups = {g["id"] for g in job.get("speakers", [])}
    additions = [dict(part, id=digest([item["id"], i])[:32], confirmed=False)
                 for item in items for i, part in enumerate(item["parts"])]
    covered = _union([(p["start_us"], p["end_us"]) for p in additions])
    ends = [end for _, end in covered]
    turns = []
    for turn in job.get("speaker_turns", []):
        if turn.get("speaker_id") in groups:
            turns.append(turn)
        else:
            for start, end in _uncovered([(turn["start_us"], turn["end_us"])], covered, ends):
                turns.append(dict(turn, start_us=start, end_us=end,
                                  id=digest([turn["id"], start, end])[:32]))
    return sorted(turns + additions, key=lambda t:(t["start_us"], t["end_us"], t["id"]))


def _without_derived_labels(cues, items):
    from .readiness import _union
    spans = _union([(item["start_us"],item["end_us"]) for item in items])
    ends = [end for _,end in spans]
    result = []
    for cue in cues:
        index = bisect_right(ends,cue["start_us"])
        if (index < len(spans) and spans[index][0] < cue["end_us"] and not cue.get("speaker_override")
                and not (cue.get("confirmed") and not cue.get("speaker_id"))):
            cue = dict(cue,speaker_id="",speaker="",confirmed=False,
                       speaker_warning="Speaker timing changed; awaiting voice grouping")
        result.append(cue)
    return result


def effective_cues(job):
    state = job.get("voice_passages") or {}
    if not state or state.get("context") == context(job):
        return job.get("cues", [])
    return _without_derived_labels(job.get("cues", []),state.get("items", []))


def pending(job):
    from .readiness import unclustered_spans
    state = job.get("voice_passages") or {}
    if (state.get("policy") == POLICY and state.get("context") == context(job)
            and state.get("basis") == basis(job)):
        return False
    return bool(unclustered_spans(_analysis_job(job)))


def _voices(job):
    from .readiness import guest_root
    groups = {g["id"]:g for g in job.get("speakers", [])}
    known, people = {}, {}
    for group in groups.values():
        if (group.get("person_id") and group.get("confirmed") and
                group.get("portrait_confirmed") and not group.get("not_main")):
            target = people.setdefault(group["person_id"], group["id"])
            known[group["id"]] = target
    guest = job.get("host_reuse", {}).get("guest_id", "")
    if guest in groups and not groups[guest].get("not_main"):
        known.setdefault(guest, guest)
    for identity in groups:
        root = guest_root(groups, identity)
        if root in known:
            known[identity] = known[root]
    return known, people


def basis(job):
    return digest(_voices(job))


def fragment_host(job, identity, host_people, *, assignments=None):
    turns = job.get("speaker_turns", [])
    spans = [(t["start_us"],t["end_us"]) for t in turns if t.get("speaker_id") == identity]
    if not spans or sum(b-a for a,b in spans) >= SHORT_US:
        return ""
    hosts = {g["id"]:g["person_id"] for g in job.get("speakers", [])
             if g.get("person_id") in host_people and g.get("confirmed") and g.get("portrait_confirmed")
             and not g.get("not_main")}
    hosts.update({key:person for key,person in (assignments or {}).items() if person in host_people})
    choices = set()
    for start,end in spans:
        other = [t for t in turns if t.get("speaker_id") != identity]
        if any(t["start_us"] < end and t["end_us"] > start for t in other):
            return ""
        left = max((t for t in other if 0 <= start-t["end_us"] <= NEAR_US),
                   key=lambda t:t["end_us"],default={})
        right = min((t for t in other if 0 <= t["start_us"]-end <= NEAR_US),
                    key=lambda t:t["start_us"],default={})
        neighbors = {hosts[t["speaker_id"]] for t in (left,right) if t.get("speaker_id") in hosts}
        if len(neighbors) != 1:
            return ""
        choices.update(neighbors)
    return next(iter(choices)) if len(choices) == 1 else ""


def _analysis_job(job):
    state = job.get("voice_passages") or {}
    if state.get("basis") == basis(job) and state.get("policy") == POLICY:
        return job
    # New confirmed neighbors can improve defaults, but never undo a correction.
    return dict(job,cues=_without_derived_labels(effective_cues(job),
                    [item for item in state.get("items", []) if not item.get("manual")]),
                voice_passages={**state,"items":[item for item in active_items(job) if item.get("manual")]})


def plan(job, references, samples, *, query, split=None):
    from .readiness import unclustered_spans, review_passages
    from .voice_matching import best_match, voice_scores
    job = _analysis_job(job)
    known, people = _voices(job)
    signature = context(job)
    groups, created = {g["id"]:g for g in job.get("speakers", [])}, []
    items = copy.deepcopy(active_items(job))
    turns = effective_turns(job)
    before = sorted(turns, key=lambda t:t["end_us"])
    after = sorted(turns, key=lambda t:t["start_us"])
    ends, starts = [t["end_us"] for t in before], [t["start_us"] for t in after]
    boundaries = sorted({c[k] for c in job.get("cues", []) for k in ("start_us", "end_us")})
    unresolved = []

    def group_for(key, *, review=False):
        identity = digest([job.get("source_hash"), POLICY, key])[:32]
        if identity not in groups:
            number = max((int(g["label"].split()[-1]) for g in groups.values()),default=0)+1
            group = Speaker(id=identity, label=f"Speaker {number}", not_main=not review,
                            review_required=review).model_dump()
            groups[identity] = group
            created.append(group)
        return identity

    def add(start, end, kind, parts, reason):
        items.append({"id":digest([signature, start, end])[:32], "start_us":start, "end_us":end,
                      "kind":kind, "parts":[{"start_us":a,"end_us":b,"speaker_id":g}
                                            for a,b,g in parts if b>a], "reason":reason})

    def other(start, end):
        add(start,end,"other",[(start,end,group_for("other"))],
            "Too little reliable speech or no close voice; kept as other audio.")

    for span in review_passages(unclustered_spans(job)):
        start, end = span["start_us"], span["end_us"]
        # Explicit caption decisions are not evidence to overwrite.
        if any(c.get("speaker_override") and c["start_us"] < end and c["end_us"] > start
               for c in job.get("cues", [])):
            continue
        left_i, right_i = bisect_right(ends,start)-1, bisect_left(starts,end)
        left = before[left_i] if left_i >= 0 else {}
        right = after[right_i] if right_i < len(after) else {}
        previous = known.get(left.get("speaker_id")) if start-left.get("end_us",-NEAR_US-1) <= NEAR_US else None
        following = known.get(right.get("speaker_id")) if right.get("start_us",end+NEAR_US+1)-end <= NEAR_US else None
        if end-start <= 12_000_000 and previous and following:
            if previous == following:
                add(start,end,"continuity",[(start,end,previous)],"Same voice on both sides.")
            else:
                middle = (start+end)//2
                candidates = [b for b in boundaries if start < b < end]
                point = min(candidates,key=lambda b:abs(b-middle)) if candidates else (
                    split(start,end) if split else middle)
                point = max(start+1,min(end-1,point))
                add(start,end,"transition",[(start,point,previous),(point,end,following)],
                    "Speaker change aligned to a caption boundary or local pause.")
        elif end-start < SHORT_US and (previous or following):
            target = previous or following
            add(start,end,"nearest",[(start,end,target)],"Brief speech attached to its neighboring voice.")
        else:
            unresolved.append((start,end))
    refs = [dict(r,person_id=people.get(r["person_id"],"absent:"+r["person_id"])) for r in references]
    for identity, data in samples.items():
        if identity in known:
            refs.append(dict(data,person_id=known[identity]))
    buckets = []
    for start,end in unresolved:
        if (buckets and start-buckets[-1][-1][1] <= 3_000_000 and
                sum(b-a for a,b in buckets[-1])+end-start <= 18_000_000):
            buckets[-1].append((start,end))
        else:
            buckets.append([(start,end)])
    for spans in buckets:
        evidence = query(spans) if refs and sum(b-a for a,b in spans) >= SHORT_US else None
        scores = sorted(({"person_id":person,"score":sum(values)/len(values)}
                         for person,values in voice_scores(evidence,refs).items()),
                        key=lambda s:-s["score"]) if evidence else []
        winner = best_match(evidence,refs,automatic=True) if evidence else None
        tied = (len(scores)>1 and scores[0]["score"] >= .48 and scores[1]["score"] >= .35
                and scores[0]["score"]-scores[1]["score"] < .20)
        for start,end in spans:
            if winner and winner["person_id"] in groups:
                add(start,end,"acoustic",[(start,end,winner["person_id"])],"One current voice was clearly closest.")
            elif tied and end-start >= 3_000_000:
                pair = sorted(s["person_id"] for s in scores[:2])
                target = group_for(["tie",pair],review=True)
                add(start,end,"review",[(start,end,target)],"Two voices are similarly close; review together.")
            else:
                other(start,end)
    return {"policy":POLICY,"context":signature,"basis":basis(job),"items":items,"groups":created}


def apply(job, value):
    job["speakers"].extend(value["groups"])
    job["voice_passages"] = {key:data for key,data in value.items() if key!="groups"}


def review(job, identity):
    """Move an automatic choice to an ordinary, manually protected voice group."""
    items = copy.deepcopy(active_items(job))
    selected = next((item for item in items if item["id"] == identity),None)
    if not selected:
        raise ValueError("This voice decision is no longer current; reload the episode")
    group_id = digest(["review",job["source_hash"],identity])[:32]
    if group_id in {g["id"] for g in job["speakers"]}:
        raise ValueError("This decision is already in voice review")
    number = max((int(g["label"].split()[-1]) for g in job["speakers"]),default=0)+1
    group = Speaker(id=group_id,label=f"Speaker {number}",review_required=True).model_dump()
    selected.setdefault("automatic_parts",copy.deepcopy(selected["parts"]))
    selected.update(kind="review",manual=True,reason="Moved to voice review by you.",
                    parts=[{"start_us":selected["start_us"],"end_us":selected["end_us"],"speaker_id":group_id}])
    return {"speakers":[*job["speakers"],group],"voice_passages":{**job["voice_passages"],"items":items}}


def analyze(store, job, references, samples, *, scratch=None):
    import tempfile
    import wave
    import numpy as np
    from pathlib import Path
    from .media import command
    from .models import file_hash
    from .voice_matching import InsufficientVoice, extract_evidence
    extractor = None
    directory = store.job_dir(job["id"])
    source = directory / job["source"]
    checked = False

    def check():
        nonlocal checked
        if not checked:
            if source.resolve().parent != directory or not source.is_file() or file_hash(source) != job["source_hash"]:
                raise ValueError("Original audio missing or changed; gap recognition refused")
            checked = True

    def query(spans):
        nonlocal extractor
        check()
        if extractor is None:
            import sherpa_onnx
            from .speakers import local_models
            path, _ = local_models(store.root)
            config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(path/"embedding.onnx"),num_threads=2,debug=False)
            extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        identity = digest(spans)[:32]
        sample = dict(job,speaker_turns=[{"id":digest([a,b])[:32],"speaker_id":identity,
                       "start_us":a,"end_us":b,"confirmed":False} for a,b in spans])
        try:
            return extract_evidence(store,sample,identity,extractor,pool_short=True,scratch=scratch)
        except InsufficientVoice:
            return None

    def split(start,end):
        check()
        with tempfile.TemporaryDirectory(prefix="changeover-",dir=scratch or directory) as temporary:
            path = Path(temporary)/"transition.wav"
            command(["ffmpeg","-nostdin","-v","error","-y","-ss",str(start/1e6),"-i",str(source),
                     "-t",str((end-start)/1e6),"-vn","-ac","1","-ar","16000","-c:a","pcm_s16le",str(path)],
                    timeout=90,guard_path=directory)
            with wave.open(str(path)) as audio:
                pcm = np.frombuffer(audio.readframes(audio.getnframes()),dtype="<i2").astype(np.float32)
        window = 320
        count = len(pcm)//window
        if count < 4:
            return (start+end)//2
        energy = np.mean(pcm[:count*window].reshape(count,window)**2,axis=1)
        lo,hi = max(1,count//5),min(count-1,count*4//5)
        center = count/2
        index = min(range(lo,hi),key=lambda i:(energy[i],abs(i-center)))
        return start+index*20_000

    return plan(job,references,samples,query=query,split=split)
