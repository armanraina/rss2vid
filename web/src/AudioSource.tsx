import {useEffect,useRef,useState} from "react";
import {api,ApiError,Job,post,time} from "./types";
import {errorText} from "./libraryTypes";

type Track={name:string;duration_us:number|null};
type SavedTrack=Track&{source_hash:string};
type SourceStatus={mode:"feed"|"local";revision:number;current:Track;feed:Track;issue:string|null;saved?:SavedTrack[]};
type Candidate=Track&{token:string;same_audio:boolean;recovers_edits:boolean};
type Review={from:SourceStatus;next:{kind:"feed"}|{kind:"pick"|"saved";file:Candidate}};
const modeName=(mode:SourceStatus["mode"])=>mode==="local"?"Local audio":"Feed audio";
const describe=(track:Track)=>{
  const us=track.duration_us,ms=us===null?0:Math.floor(us/1000)%1000;
  return `${track.name} · ${us===null?"duration unavailable":time(us)+(ms?`.${String(ms).padStart(3,"0")}`:"")}`;
};
const workPending=(job:Job)=>!!job.workflow?.preview_pending||
  job.tasks?.some(t=>["queued","running"].includes(t.status))||["queued","working"].includes(job.library_item?.status||"")||
  job.library_item?.origin==="daily"&&["held","failed"].includes(job.library_item.status);

export default function AudioSource({job,disabled,dirty,focusOnOpen,action,flush,refresh,onChanged}:{
  job:Job;disabled:boolean;dirty:boolean;focusOnOpen:boolean;action:(work:()=>Promise<void>)=>Promise<void>;
  flush:()=>Promise<Job|undefined>;refresh:()=>Promise<void>;onChanged:(revision:number,message:string)=>Promise<void>;
}){
  const path=`/jobs/${job.id}/audio-source`;
  const [status,setStatus]=useState<SourceStatus>(),[review,setReview]=useState<Review>();
  const [readError,setReadError]=useState(""),[version,reload]=useState(0);
  const [error,setError]=useState(""),[progress,setProgress]=useState("");
  const heading=useRef<HTMLHeadingElement>(null);
  useEffect(()=>{if(focusOnOpen)heading.current?.focus();},[focusOnOpen]);
  useEffect(()=>{
    let active=true;setReadError("");
    api<SourceStatus>(path).then(value=>{if(active)setStatus(prev=>prev&&prev.revision>value.revision?prev:value);})
      .catch(reason=>{if(active){setStatus(undefined);setReadError(errorText(reason));}});
    return ()=>{active=false;};
  },[path,job.revision,job.source_issue,version]);
  const blocked=disabled||!!progress||!!workPending(job);
  const stale=!!review&&(dirty||review.from.revision!==job.revision||review.from.revision!==status?.revision);
  function run(label:string,work:()=>Promise<void>,confirming=false){
    if(blocked)return;
    void action(async()=>{
      setProgress(label);setError("");
      try{await work();}
      catch(reason){
        setError(confirming?`${errorText(reason)} Check the current source, then choose again.`:errorText(reason));
        if(confirming||reason instanceof ApiError&&reason.status===409){
          setReview(undefined);reload(v=>v+1);
          await refresh();
        }
      }finally{setProgress("");}
    });
  }
  async function ready(){
    const saved=await flush();
    if(!saved||saved.id!==job.id)throw new Error("Reload this episode before changing its audio source.");
    if(workPending(saved))throw new Error("Wait for pending episode work to finish before changing audio.");
    return saved;
  }
  function compare(kind:"pick"|"saved"|"feed",hash?:string){
    run(kind==="pick"?"Choose a local audio file in the system picker…":"Checking audio source…",async()=>{
      const saved=await ready();
      const from=status?.revision===saved.revision?status:await api<SourceStatus>(path);
      setStatus(from);
      if(from.revision!==saved.revision){
        await refresh();throw new Error("The episode changed. Check the current audio and choose again.");
      }
      if(kind==="feed"){setReview({from,next:{kind}});return;}
      const file=await post<Candidate|null>(`${path}/${kind}`,{revision:from.revision,...(kind==="saved"?{source_hash:hash}:{})});
      if(file)setReview({from,next:{kind,file}});
    });
  }
  function confirm(){
    if(!review||stale)return;
    const {from,next}=review;
    run("Changing the episode audio…",async()=>{
      const saved=await ready();
      if(saved.revision!==from.revision)throw new Error("The episode changed. Cancel this comparison and choose the audio again.");
      const result=next.kind==="feed"?await post<SourceStatus>(`${path}/restore`,{revision:from.revision}):
        await post<SourceStatus>(`${path}/apply`,{revision:from.revision,token:next.file.token});
      setReview(undefined);setStatus(result);
      await onChanged(result.revision,`Now using ${modeName(result.mode).toLowerCase()}: ${result.current.name}.`);
    },true);
  }
  const next=review?.next,file=next&&next.kind!=="feed"?next.file:undefined;
  return <section className="episode-audio-source" aria-label="Audio source">
    <h3 ref={heading} tabIndex={-1}>Audio source</h3>
    {!status&&!readError&&<p role="status">Checking episode audio…</p>}
    {readError&&<p className="error" role="alert">Cannot read the audio source: {readError}{" "}
      <button className="quiet" onClick={()=>reload(v=>v+1)}>Retry audio source</button></p>}
    {status?.issue&&<p className="warning" role="alert">{status.issue}</p>}
    {error&&<p role="alert" className="error">{error}</p>}
    {progress&&<p role="status">{progress}</p>}
    {status&&!review&&<>
      <p>Current · {modeName(status.mode)}: <strong>{describe(status.current)}</strong></p>
      <div className="toolbar">
        {status.mode==="local"&&status.issue&&job.source_hash&&<button className="quiet"
          disabled={blocked||status.revision!==job.revision} onClick={()=>compare("saved",job.source_hash)}>Verify managed copy</button>}
        <button className="quiet" disabled={blocked||status.revision!==job.revision} onClick={()=>compare("pick")}>Choose local audio…</button>
        {status.mode==="local"&&<button className="quiet" disabled={blocked||status.revision!==job.revision}
          onClick={()=>compare("feed")}>Restore feed audio…</button>}
      </div>
      <p className="muted">Local files up to 1 GiB, for this episode only. Choose a file with the same audio bytes to return to its saved edits.</p>
      {!!status.saved?.length&&<details><summary>Previously imported audio ({status.saved.length})</summary>
        <ul>{status.saved.map(track=><li key={track.source_hash}>{describe(track)}{" "}
          <button className="quiet" disabled={blocked||status.revision!==job.revision} aria-label={`Review saved audio: ${track.name}`}
            onClick={()=>compare("saved",track.source_hash)}>Review</button></li>)}</ul></details>}
      {workPending(job)&&<p className="muted">Finish or stop pending episode work before switching audio.</p>}
    </>}
    {review&&next&&<div role="group" aria-label="Compare audio sources">
      <h4>Review audio source change</h4>
      <p>Current · {modeName(review.from.mode)}: <strong>{describe(review.from.current)}</strong><br/>
        {next.kind==="feed"?"Restore · Feed audio":next.kind==="saved"?"Use · Saved local audio":"Use · Local audio"}:{" "}
        <strong>{describe(file??review.from.feed)}</strong></p>
      {file?.same_audio?<p>The audio bytes match. Your transcript, edits, voice assignments, Reels and exact-file approvals stay current.
        {review.from.issue?" Confirm to repair the managed copy.":""}</p>:<>
        <p>{next.kind==="feed"?"If the feed audio differs, the":"The"} current transcript, manual edits, Reels, voice assignments and outputs
          stay saved with their recording but become inactive. Approvals do not carry over to different audio.</p>
        <p>{file?.recovers_edits?"This recording has a saved timeline. Switching brings its previous work back.":
          next.kind==="feed"?"Matching bytes keep their edits and approvals. If the cached feed audio is missing or changed, prepare it separately to download it again. Its saved timeline returns only for matching bytes.":
          "This recording needs separate preparation."}</p>
      </>}
      <p className="muted">{next.kind==="pick"?"Only after confirmation, one verified copy (up to 1 GiB) is kept on this computer. Your original stays untouched. ":
        next.kind==="saved"?"Uses the managed copy; the original file is not needed. ":"Your imported audio remains available here. "}
        Switching does not start preparation, rendering or an upload.</p>
      {stale&&<p className="warning" role="alert">The episode changed. Cancel this comparison and choose the audio again before confirming.</p>}
      <div className="toolbar"><button disabled={blocked||stale} onClick={confirm}>
        {next.kind==="feed"?"Confirm restore feed audio":"Confirm use local audio"}</button>
        <button className="quiet" disabled={!!progress} onClick={()=>{setReview(undefined);setError("");}}>Cancel</button></div>
    </div>}
  </section>;
}
