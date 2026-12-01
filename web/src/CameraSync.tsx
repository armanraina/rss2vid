import {useEffect,useRef,useState} from "react";
import {CameraRecording} from "./CameraPicker";
import {errorText} from "./libraryTypes";

export function microseconds(value:string){
  if(!value.trim())return null;
  const us=Math.round(Number(value)*1e6);
  return Number.isSafeInteger(us)?us:null;
}

export default function CameraSync({jobId,recording,duration,disabled,align,local}:{
  jobId:string;recording:CameraRecording;duration:number;disabled:boolean;align:(hint?:number)=>void;local:boolean;
}){
  const [hint,setHint]=useState(""),[rss,setRss]=useState(""),[camera,setCamera]=useState("");
  const [clip,setClip]=useState<Blob|null>(null),[url,setUrl]=useState(""),[checking,setChecking]=useState(false);
  const [error,setError]=useState("");
  const request=useRef<AbortController|null>(null);
  useEffect(()=>()=>{request.current?.abort();},[]);
  useEffect(()=>{
    if(!clip){setUrl("");return;}
    const url=URL.createObjectURL(clip);setUrl(url);return()=>URL.revokeObjectURL(url);
  },[clip]);
  const rssUs=microseconds(rss),cameraUs=microseconds(camera),hintUs=microseconds(hint);
  const validPair=rssUs!==null&&rssUs>=0&&rssUs<=duration-500_000&&cameraUs!==null&&cameraUs>=0&&cameraUs<=recording.duration_us-500_000;
  const validHint=(us:number|null)=>us!==null&&Math.abs(us)<=14_400e6;
  async function check(){
    if(!validPair||checking||disabled)return;
    const controller=new AbortController();request.current=controller;
    setChecking(true);setError("");setClip(null);
    try{
      const response=await fetch(`/api/library/jobs/${jobId}/camera/check`,{method:"POST",signal:controller.signal,
        headers:{"Content-Type":"application/json"},body:JSON.stringify({recording_id:recording.id,rss_us:rssUs,camera_us:cameraUs})});
      if(!response.ok){
        const detail=await response.json().catch(()=>({}));
        throw new Error(typeof detail.detail==="string"?detail.detail:`Sync check failed (${response.status}).`);
      }
      if(response.headers.get("content-type")?.split(";")[0]!=="video/mp4")throw new Error("The sync check did not return an MP4.");
      const blob=await response.blob();
      if(!blob.size)throw new Error("The sync check returned an empty MP4.");
      if(!controller.signal.aborted)setClip(blob);
    }catch(error){if(!controller.signal.aborted)setError(errorText(error));}
    finally{if(!controller.signal.aborted)setChecking(false);}
  }
  const audio=local?"local audio":"RSS audio",clock=local?"local audio":"RSS";
  return <section className="panel camera-sync"><h3>Sync camera to {audio}</h3>
    <p>Find the shared audio automatically. Camera audio is used to find the match, not in the finished video.</p>
    <label>Offset hint in seconds (optional)<input type="number" step="any" min="-14400" max="14400" placeholder="e.g. −2.5 or 12"
      value={hint} disabled={disabled||checking} onChange={event=>setHint(event.target.value)}/></label>
    <p className="muted">Camera time minus {clock} time. For example, camera 12 s and {clock} 10 s gives +2 s.</p>
    {!!hint.trim()&&!validHint(hintUs)&&<p className="warning">Enter an offset within ±4 hours.</p>}
    <button disabled={disabled||checking||!!hint.trim()&&!validHint(hintUs)} onClick={()=>align(hintUs??undefined)}>Auto-sync camera</button>
    <details><summary>Check sync manually</summary>
      <p>Enter the same spoken moment on each clock, leaving at least half a second on both. Check the picture against the {audio}, then retry sync with that offset.</p>
      <div className="camera-times">
        <label>{local?"Local audio":"RSS"} time (seconds)<input type="number" min="0" step="any" value={rss} disabled={disabled||checking}
          onChange={event=>{setRss(event.target.value);setClip(null);setError("");}}/></label>
        <label>Camera time (seconds)<input type="number" min="0" step="any" value={camera} disabled={disabled||checking}
          onChange={event=>{setCamera(event.target.value);setClip(null);setError("");}}/></label>
      </div>
      <button className="quiet" disabled={disabled||checking||!validPair} onClick={()=>void check()}>Play local sync check</button>
      {checking&&<p role="status">Preparing a short sync check…</p>}
      {error&&<p className="error" role="alert">{error}</p>}
      {url&&clip&&validPair&&<><video key={url} src={url} controls playsInline aria-label={`Local sync check with ${audio}`}
        onError={()=>setError("This sync check could not be played. Try different times or retry the check.")}/>
        <p>{local?"Local":"RSS"} audio only. This temporary clip cannot be approved, exported or published.</p>
        <button className="quiet" disabled={disabled||!!error||!validHint(cameraUs-rssUs)} onClick={()=>{
          const offset=cameraUs-rssUs;setHint(String(offset/1e6));align(offset);
        }}>Retry auto-sync with checked offset ({(cameraUs-rssUs)/1e6} s)</button></>}
    </details>
  </section>;
}
