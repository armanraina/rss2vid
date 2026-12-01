import {useEffect, useId, useState} from "react";
import {api, Artifact, Clip, Job, post, seconds, time} from "./types";

type Exported = {directory:string; export_id:string; download_url:string};
export interface ReelJob extends Job {reels_export?:Exported}
export type ReelsPanelProps = {
  job:Job; busy:boolean; flush:()=>Promise<Job|undefined>; receive:(job:Job)=>void;
  action:(work:()=>Promise<void>)=>Promise<void>;
};

function ClipEditor({clip,disabled,onSave}:{
  clip:Clip;disabled:boolean;
  onSave:(value:{start_us:number;end_us:number;title:string})=>void;
}) {
  const [start,setStart]=useState(String(seconds(clip.start_us)));
  const [end,setEnd]=useState(String(seconds(clip.end_us)));
  const [title,setTitle]=useState(clip.title);
  useEffect(()=>{
    setStart(String(seconds(clip.start_us)));setEnd(String(seconds(clip.end_us)));setTitle(clip.title);
  },[clip.start_us,clip.end_us,clip.title]);
  return <details className="reel-trim">
    <summary>Trim or rename</summary>
    <form onSubmit={event=>{
      event.preventDefault();
      onSave({start_us:Math.round(Number(start)*1e6),end_us:Math.round(Number(end)*1e6),title});
    }}>
      <fieldset disabled={disabled}>
        <legend>Trim this reel · 15–90 seconds</legend>
        <label>Hook / title<input required maxLength={120} value={title}
          onChange={event=>setTitle(event.target.value)}/></label>
        <label>Start in seconds<input required type="number" min="0" step="0.001" value={start}
          onChange={event=>setStart(event.target.value)}/></label>
        <label>End in seconds<input required type="number" min="0" step="0.001" value={end}
          onChange={event=>setEnd(event.target.value)}/></label>
        <button type="submit">Save trim</button>
      </fieldset>
    </form>
  </details>;
}

function ScriptPicker({job,disabled,onPick}:{
  job:Job;disabled:boolean;
  onPick:(value:{start_us:number;end_us:number;title:string})=>void;
}) {
  const [first,setFirst]=useState(""), [last,setLast]=useState(""),[open,setOpen]=useState(false);
  const start=job.cues.find(cue=>cue.id===first), end=job.cues.find(cue=>cue.id===last);
  const duration=start&&end?end.end_us-start.start_us:0;
  return <details className="reel-script" onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>Pick from script</summary>
    <p>Choose the first and last sentence of a contiguous 15–90 second reel. No cue editing required.</p>
    {open&&(!job.cues.length?<p>Prepare this episode's transcript first.</p>:<form onSubmit={event=>{
      event.preventDefault();
      if(start&&end)onPick({start_us:start.start_us,end_us:end.end_us,title:start.text.slice(0,120)});
    }}>
      <fieldset disabled={disabled}>
        <legend>Script selection</legend>
        <label>Start at<select required value={first} onChange={event=>setFirst(event.target.value)}>
          <option value="">Choose first sentence</option>
          {job.cues.map(cue=><option key={cue.id} value={cue.id}>
            {time(cue.start_us)} · {cue.text.slice(0,180)}
          </option>)}
        </select></label>
        <label>End after<select required value={last} onChange={event=>setLast(event.target.value)}>
          <option value="">Choose last sentence</option>
          {job.cues.map(cue=><option key={cue.id} value={cue.id}>
            {time(cue.end_us)} · {cue.text.slice(0,180)}
          </option>)}
        </select></label>
        {start&&end&&<p role="status">{seconds(duration)} seconds selected</p>}
        <button type="submit" disabled={duration<15e6||duration>90e6}>Keep selection as reel</button>
      </fieldset>
    </form>)}
  </details>;
}

export default function ReelsPanel({job,busy,flush,receive,action}:ReelsPanelProps) {
  const heading=useId();
  const [error,setError]=useState(""), [exported,setExported]=useState<Exported|null>(null);
  const [watched,setWatched]=useState<string[]>([]);
  const active=!!job.tasks?.some(task=>task.status==="queued"||task.status==="running");
  const disabled=busy||active;
  useEffect(()=>{setError("");setExported(null);setWatched([]);},[job.id]);
  useEffect(()=>{
    if(!active)return;
    const controller=new AbortController();
    const timer=setTimeout(()=>{
      void api<ReelJob>(`/jobs/${job.id}/reels`,{signal:controller.signal}).then(receive).catch(reason=>{
        if(!controller.signal.aborted)setError(reason instanceof Error?reason.message:String(reason));
      });
    },1500);
    return ()=>{clearTimeout(timer);controller.abort();};
  },[active,job.id,job.tasks,receive]);
  const mutate=(suffix:string,body:object,media=false)=>void action(async()=>{
    setError("");
    try {
      const current=await flush();
      if(!current)throw new Error("Save or reload the episode before changing its reels.");
      const result=await post<ReelJob>(`/jobs/${current.id}/reels/${suffix}`,
        {...body,revision:current.revision,
          ...(media?{audio_revision:current.audio_settings.show_revision}:{})});
      receive(result);
      if(result.reels_export)setExported(result.reels_export);
    } catch(reason) {
      setError(reason instanceof Error?reason.message:String(reason));
    }
  });
  const artifacts=job.artifacts??[];
  function currentArtifact(clip:Clip,sample:boolean):Artifact|undefined {
    return artifacts.find(artifact=>artifact.snapshot.output_id===clip.id&&artifact.sample===sample&&!artifact.stale);
  }
  return <section className="reel-panel" aria-labelledby={heading}>
    <header>
      <h2 id={heading}>Reels · Instagram local export</h2>
      <p>Keep a moment, watch its vertical video, then approve and export that exact file.
        No Instagram connection or upload is available.</p>
      <p>Up to three candidates are prepared once per transcript revision using local sentence
        boundaries and speech timing—not semantic highlight AI. Opening this panel generates nothing.</p>
    </header>
    {error&&<p role="alert">{error}</p>}
    {active&&<p role="status">Episode work is in progress. Reels are read-only until it finishes.</p>}
    {exported&&<div role="status" className="reel-export">
      <p>Verified reel exported locally. Only this clip is included.</p>
      <p><a href={exported.download_url} download>Download the exported MP4</a></p>
      <p>Local folder: <code>{exported.directory}</code></p>
    </div>}
    <ScriptPicker job={job} disabled={disabled} onPick={value=>mutate("pick",value)}/>
    {!job.clips.length&&<p>No candidates yet. Prepare the episode, or pick a moment from its script.</p>}
    <ul className="reel-list">
      {job.clips.map(clip=>{
        const final=currentArtifact(clip,false), sample=currentArtifact(clip,true);
        const video=final??sample;
        const status=clip.rejected?"Skipped":!clip.selected?"Needs selection":
          final?.decision==="approved"?"Exact final approved":
          final?.decision==="rejected"?"Final rejected":final?"Final needs review":
          sample?"Sample ready":"Kept · video not requested";
        const excerpt=job.cues.filter(cue=>cue.start_us<clip.end_us&&cue.end_us>clip.start_us)
          .map(cue=>cue.text).join(" ");
        return <li key={clip.id} className="reel-card" id={`reel-${clip.id}`}>
          <article aria-labelledby={`reel-title-${clip.id}`}>
            <header><h3 id={`reel-title-${clip.id}`}>{clip.title}</h3>
              <p>{time(clip.start_us)}–{time(clip.end_us)} · {seconds(clip.end_us-clip.start_us)} seconds · {status}</p>
              <p>{clip.provenance}{clip.rationale?` · ${clip.rationale}`:""}</p>
            </header>
            <blockquote>{excerpt||clip.title}</blockquote>
            <div className="reel-actions">
              <button type="button" disabled={disabled||(clip.selected&&!clip.rejected)}
                onClick={()=>mutate(`${clip.id}/edit`,{decision:"keep"})}>Keep</button>
              <button type="button" disabled={disabled||clip.rejected}
                onClick={()=>mutate(`${clip.id}/edit`,{decision:"skip"})}>Skip</button>
            </div>
            <ClipEditor clip={clip} disabled={disabled} onSave={value=>mutate(`${clip.id}/edit`,value)}/>
            {clip.selected&&!clip.rejected&&<>
              <div className="reel-actions">
                <button type="button" disabled={disabled||!!sample}
                  onClick={()=>mutate(`${clip.id}/render`,{sample:true},true)}>Render vertical sample</button>
                <button type="button" disabled={disabled||!!final}
                  onClick={()=>mutate(`${clip.id}/render`,{sample:false},true)}>Render final 9:16 MP4</button>
              </div>
              {video?<figure>
                <video key={video.id} controls preload="metadata" playsInline
                  aria-label={`${video.sample?"Sample":"Final"} vertical video: ${clip.title}`}
                  src={`/api/artifacts/${video.id}/video.mp4`}
                  poster={`/api/artifacts/${video.id}/preview.png`}
                  onError={()=>setError("This exact vertical file could not be played. Check the launcher or render a current version before approving it.")}
                  onEnded={()=>setWatched(current=>current.includes(video.id)?current:[...current,video.id])}>
                  <track kind="captions" src={`/api/artifacts/${video.id}/captions.vtt`}
                    srcLang={job.language} label="Transcript captions" default/>
                </video>
                <figcaption>{video.sample?"Actual encoded sample · not exportable":
                  "Actual encoded final · 1080 × 1920 · independent exact-file review"}</figcaption>
              </figure>:<p>No draft MP4 exists. Request a real sample or final when ready.</p>}
              {final&&<fieldset disabled={disabled}>
                <legend>Review this exact reel final</legend>
                <label><input type="checkbox" checked={watched.includes(final.id)}
                  onChange={event=>setWatched(current=>event.target.checked
                    ?[...current.filter(id=>id!==final.id),final.id]:current.filter(id=>id!==final.id))}/>
                  I watched this exact final video and checked its words, timing, audio and visuals.
                </label>
                <button type="button" disabled={!watched.includes(final.id)||final.decision==="approved"}
                  onClick={()=>mutate(`${clip.id}/decision`,{artifact_id:final.id,decision:"approved"},true)}>
                  Approve this reel only
                </button>
                <button type="button" disabled={final.decision==="rejected"}
                  onClick={()=>mutate(`${clip.id}/decision`,{artifact_id:final.id,decision:"rejected"},true)}>
                  Reject this final
                </button>
                <button type="button" disabled={final.decision!=="approved"}
                  onClick={()=>mutate(`${clip.id}/export`,{artifact_id:final.id},true)}>
                  Export this reel for Instagram · local only
                </button>
              </fieldset>}
            </>}
          </article>
        </li>;
      })}
    </ul>
  </section>;
}
