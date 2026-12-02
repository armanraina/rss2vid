"""Bounded speaking-timing association, never appearance/face identification."""
from itertools import permutations

import numpy as np


def association(speech,motion,*,confirmed_samples):
    people,tracks=list(speech),list(motion)
    if not people or not tracks:
        return {"mode":"review","people":{},"reason":"Not enough speaking and camera evidence."}
    if len(people)>6 or len(tracks)>8:
        raise ValueError("Choose at most six people and eight camera positions.")
    lengths={len(value) for value in [*speech.values(),*motion.values()]}
    if len(lengths)!=1:
        raise ValueError("Speaking and camera motion evidence must be aligned.")
    size=next(iter(lengths))
    if size>600:
        raise ValueError("Camera speaking evidence is limited to one minute at ten samples per second.")
    arrays={key:np.asarray(value,dtype=float) for key,value in motion.items()}
    spoken={key:np.asarray(value,dtype=float) for key,value in speech.items()}
    if any(not np.isfinite(value).all() for value in [*arrays.values(),*spoken.values()]):
        raise ValueError("Speaking and motion evidence must contain finite values.")
    enough=(size>=60 and len(tracks)>=len(people) and
            all(np.count_nonzero(value)>=30 and np.count_nonzero(value==0)>=10 for value in spoken.values()))
    if not enough:
        return {"mode":"review","people":{},"reason":"More isolated speaking is needed in the short samples."}

    def correlation(a,b):
        x,y=a-a.mean(),b-b.mean()
        denominator=np.linalg.norm(x)*np.linalg.norm(y)
        return float(np.dot(x,y)/denominator) if denominator>1e-8 else 0.

    scores={(person,track):correlation(spoken[person],arrays[track])
            for person in people for track in tracks}
    ranked=sorted(((sum(scores[p,t] for p,t in zip(people,order))/len(people),order)
                   for order in permutations(tracks,len(people))),reverse=True)
    best,order=ranked[0]
    margin=best-ranked[1][0] if len(ranked)>1 else best
    clear=(best>=.65 and margin>=.3 and all(scores[p,t]>=.55 for p,t in zip(people,order)))
    if not clear:
        return {"mode":"review","people":{},"reason":"Speaking timing is uncertain or positions are tied.",
                "score":best,"margin":margin}
    return {"mode":"automatic" if confirmed_samples>=3 else "suggested",
            "people":dict(zip(people,order)),"score":best,"margin":margin,
            "reason":"Associated from short-sample speaking timing, not face likeness."}
