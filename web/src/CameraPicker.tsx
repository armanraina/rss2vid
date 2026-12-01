import {useEffect,useRef,useState} from "react";
import {errorText,LibraryEpisode} from "./libraryTypes";
import {post,time} from "./types";

export type CameraRecording={id:string;name:string;duration_us:number;capture_time:string|null};
type Picked=CameraRecording&{suggestions:{identity:string;title:string;reason:string}[]};

export default function CameraPicker({feed,rows,disabled,replace=false,action,beforeAttach,onAttached}:{
  feed:string;rows:LibraryEpisode[];disabled:boolean;replace?:boolean;
  action:(work:()=>Promise<void>)=>Promise<void>;beforeAttach?:()=>Promise<unknown>;onAttached:(id:string)=>void;
}){
  const [picked,setPicked]=useState<Picked|null>(null),[identity,setIdentity]=useState("");
  const [progress,setProgress]=useState("");
  const [picking,setPicking]=useState(false),[error,setError]=useState("");
  const live=useRef(false);
  useEffect(()=>{live.current=true;return()=>{live.current=false;};},[]);
  const catalog=rows.filter(row=>row.feed===feed);
  const selected=catalog.find(row=>row.identity===identity);
  const suggestions=picked?.suggestions.filter(s=>catalog.some(row=>row.identity===s.identity))||[];
  return <div className="camera-picker">
    {!picked&&<button className="quiet" disabled={picking||!feed} onClick={()=>void (async()=>{
      setPicking(true);setError("");
      setProgress("Choose a local camera recording in the system file picker.");
      try{
        const recording=await post<Picked|null>("/library/camera/pick",{feed});
        if(!live.current)return;
        const matches=recording?.suggestions.filter(s=>catalog.some(row=>row.identity===s.identity));
        setIdentity(matches?.length===1?matches[0].identity:"");setPicked(recording);
      }catch(error){if(live.current)setError(errorText(error));}
      finally{if(live.current){setProgress("");setPicking(false);}}
    })()}>{replace?"Replace camera recording":"Add camera recording"}</button>}
    {progress&&<p role="status">{progress}</p>}
    {error&&<p className="error" role="alert">{error}</p>}
    {picked&&<section className="panel" aria-label="Match camera recording">
      <p className="eyebrow">Local camera recording</p><h3>{picked.name}</h3>
      <p>{time(picked.duration_us)} long{picked.capture_time?` · Captured ${picked.capture_time}`:" · Capture time unavailable"}</p>
      {suggestions.length?<><p>{suggestions.length===1?"Suggested episode":"Possible episodes — choose the correct match"}:</p>
        <ul>{suggestions.map(s=><li key={s.identity}><strong>{s.title}</strong> · {s.reason}</li>)}</ul></>:
        <p>No suggested match. Choose the episode from this podcast below.</p>}
      {!catalog.length&&<p role="status">The episode list is not available yet. Wait for it to load, or refresh this podcast before attaching.</p>}
      <label>Episode for this recording<select value={selected?.identity||""} disabled={disabled||!catalog.length}
        onChange={event=>setIdentity(event.target.value)}>
        <option value="">Choose an episode</option>
        {catalog.map(row=><option key={row.identity} value={row.identity}>{row.title}{row.episode_header?` · ${row.episode_header}`:""}</option>)}
      </select></label>
      <p className="muted">Attaching replaces any camera recording for the chosen episode. The local file stays where it is.
        No file is uploaded and the waveform edition and Reels are unchanged.</p>
      <div className="toolbar"><button disabled={disabled||!selected} onClick={()=>void action(async()=>{
        if(!selected)return;
        await beforeAttach?.();if(!live.current)return;
        const result=await post<{job_id:string}>("/library/camera/attach",{feed,identity:selected.identity,recording_id:picked.id});
        if(live.current){setPicked(null);onAttached(result.job_id);}
      })}>Attach to selected episode</button>
      <button className="quiet" disabled={disabled} onClick={()=>setPicked(null)}>Cancel</button></div>
    </section>}
  </div>;
}
