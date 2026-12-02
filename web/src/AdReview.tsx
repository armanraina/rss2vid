import {useEffect,useRef,useState} from "react";
import {api,Job,post,time,withSourceVersion} from "./types";
import {errorText} from "./libraryTypes";

type Candidate={id:string;start_us:number;end_us:number;reason:string;remove:boolean};
type Review={revision:number;candidates:Candidate[];message?:string};

export default function AdReview({job,disabled,flush,refresh}:{
  job:Job;disabled:boolean;flush:()=>Promise<Job|undefined>;refresh:()=>Promise<void>;
}) {
  const [review,setReview]=useState<Review>(),[error,setError]=useState(""),[saving,setSaving]=useState(false);
  const [playing,setPlaying]=useState(""),audio=useRef<HTMLAudioElement>(null),phase=useRef(0);
  useEffect(()=>{
    let active=true;setError("");
    api<Review>(`/jobs/${job.id}/ads`).then(value=>{if(active)setReview(value);})
      .catch(reason=>{if(active)setError(errorText(reason));});
    return()=>{active=false;};
  },[job.id,job.source_hash,job.transcript_revision,job.revision]);
  async function choose(candidate:Candidate,remove:boolean) {
    setSaving(true);setError("");
    try {
      const saved=await flush();
      setReview(await post<Review>(`/jobs/${job.id}/ads/${candidate.id}`,
        {revision:saved?.revision??job.revision,remove}));
      await refresh();
    } catch(reason){setError(errorText(reason));}
    finally{setSaving(false);}
  }
  async function play(candidate:Candidate) {
    if(!audio.current)return;
    if(playing===candidate.id){audio.current.pause();setPlaying("");return;}
    setError("");setPlaying(candidate.id);phase.current=0;
    audio.current.currentTime=Math.max(0,candidate.start_us/1e6-2);
    try{await audio.current.play();}catch(reason){setPlaying("");setError(errorText(reason));}
  }
  if(!review?.candidates.length&&!error&&!review?.message)return null;
  return <section className="panel" aria-label="Ad review"><h2>Suggested ad breaks</h2>
    <p className="muted">Kept by default. Remove changes new videos only; Play checks both cut points.</p>
    {error&&<p role="alert" className="error">{error}</p>}
    {review?.message&&<p role="alert" className="warning">{review.message}</p>}
    {review?.candidates.map(candidate=><div className="setting-row" key={candidate.id}>
      <strong title={candidate.reason}>{time(candidate.start_us)}–{time(candidate.end_us)}</strong>
      <button className="quiet" disabled={saving} onClick={()=>void play(candidate)}>{playing===candidate.id?"Pause":"Play"}</button>
      <label className="check"><input type="checkbox" checked={candidate.remove} disabled={disabled||saving}
        aria-label={`Remove ad ${time(candidate.start_us)} to ${time(candidate.end_us)}`}
        onChange={event=>void choose(candidate,event.target.checked)}/>Remove</label>
    </div>)}
    <audio ref={audio} preload="none" src={withSourceVersion(`/api/jobs/${job.id}/source`,job.source_hash)}
      aria-label="Ad cut-point preview" onTimeUpdate={()=>{
        const selected=review?.candidates.find(candidate=>candidate.id===playing),player=audio.current;
        if(!selected||!player)return;
        if(!phase.current&&player.currentTime>=selected.start_us/1e6+2){
          phase.current=1;player.currentTime=Math.max(0,selected.end_us/1e6-2);
        }else if(phase.current&&player.currentTime>=selected.end_us/1e6+2){
          player.pause();setPlaying("");
        }
      }} onError={()=>{setPlaying("");setError("Could not play this boundary. Check the episode audio source.");}}/>
    {playing&&<p role="status">Playing the beginning and return…</p>}
  </section>;
}
