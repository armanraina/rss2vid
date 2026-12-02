import {useEffect,useState} from "react";
import {pollWhileVisible} from "./visiblePolling";
import {api,Artifact,Job,post,time} from "./types";
import {Destination,errorText,LibraryEpisode,progressDetail,taskState} from "./libraryTypes";
import CameraPicker,{CameraRecording} from "./CameraPicker";
import CameraSync,{microseconds} from "./CameraSync";
import YouTubePanel from "./YouTubePanel";

type Span={start_us:number;end_us:number};
type Alignment=Span&{offset_us:number;rate_ppm?:number;spans?:Span[]};
const rangeLabel=(span:Span)=>`${span.start_us/1e6}–${span.end_us/1e6} s`;
type CameraStatus={recording:CameraRecording|null;state:"none"|"ready"|"missing"|"changed";alignment:Alignment|null;source_ready:boolean};
export type CameraTask={id:string;label:string;recordingId:string};
type Action=(work:()=>Promise<void>)=>Promise<void>;
type Props={job:Job;rows:LibraryEpisode[];busy:boolean;outdated:boolean;destination:Destination|null;action:Action;
  flush:()=>Promise<Job|undefined>;refresh:()=>Promise<void>;onAttached:(id:string)=>void;onPrepare:()=>void;
  onPlaceNames:()=>void;
  task:CameraTask|null;setTask:(task:CameraTask|null)=>void};

function CameraReview({job,alignment,busy,outdated,destination,action,flush,refresh,render}:{
  job:Job;alignment:Alignment;busy:boolean;outdated:boolean;destination:Destination|null;action:Action;
  flush:Props["flush"];refresh:Props["refresh"];render:(sample:boolean,start?:number)=>void;
}){
  const artifacts=outdated?[]:job.artifacts?.filter(a=>!a.stale&&a.snapshot.output_id==="camera")||[];
  const final=artifacts.find(a=>!a.sample);
  const spans=(alignment.spans??[alignment]).filter(span=>span.start_us>=alignment.start_us&&
    span.end_us<=alignment.end_us&&span.end_us>span.start_us).sort((a,b)=>a.start_us-b.start_us);
  const [start,setStart]=useState(()=>spans.length?String(spans[0].start_us/1e6):"");
  const [watched,setWatched]=useState("");
  const [sampleError,setSampleError]=useState(""),[finalError,setFinalError]=useState("");
  const [exported,setExported]=useState<{id:string;directory:string;download_url:string}>();
  const startUs=microseconds(start);
  const valid=startUs!==null&&spans.some(span=>startUs>=span.start_us&&startUs<span.end_us);
  const sample=valid?artifacts.find(a=>a.sample&&a.snapshot.start_us===startUs):undefined;
  const held=job.speaker_readiness?.ready===false;
  const approved=final?.decision==="approved";
  const clock=job.local_audio?"local audio":"RSS";
  function decide(artifact:Artifact,decision:"approved"|"rejected"){
    void action(async()=>{
      await flush();await post(`/artifacts/${artifact.id}/decision`,{decision,note:"Reviewed in the camera edition"});
      setWatched("");await refresh();
    });
  }
  if(!spans.length)return <p className="warning">No camera ranges are verified. Retry sync before rendering.</p>;
  return <section className="panel camera-output"><p className="eyebrow">Camera edition</p><h3>Preview and review</h3>
    <p>Verified picture on the {clock} timeline: <strong>{spans.slice(0,3).map(rangeLabel).join(", ")}</strong>
      {spans.length>3?` and ${spans.length-3} more.`:"."}</p>
    {spans.length>3&&<details><summary>Show all {spans.length} verified ranges</summary>
      <ul>{spans.map(span=><li key={`${span.start_us}:${span.end_us}`}>{rangeLabel(span)}</li>)}</ul></details>}
    <p>Camera offset at {clock} time zero: {alignment.offset_us/1e6} s
      {alignment.rate_ppm?` · Camera clock rate correction: ${alignment.rate_ppm>0?"+":""}${alignment.rate_ppm} ppm`:""}.
      Outside verified coverage, including gaps between ranges, the full video uses the episode’s waveform visuals.</p>
    <label>Camera preview start ({clock} seconds)<input type="number" step="any" min={spans[0].start_us/1e6}
      value={start} onChange={event=>setStart(event.target.value)}/></label>
    {!valid&&<p className="warning">Enter a start within a verified range, before its end. Gaps have no verified footage.</p>}
    <div className="toolbar">
      <button className="quiet" disabled={busy||!valid} onClick={()=>{if(valid)render(true,startUs);}}>Render camera preview</button>
      <button disabled={busy||held} onClick={()=>render(false)}>Render full camera edition</button>
    </div>
    {held&&<p className="warning">Resolve the outstanding voices under Full episode before rendering a full camera edition.</p>}
    {sample&&<figure><figcaption>Camera sample · {clock} {sample.snapshot.start_us/1e6}–{sample.snapshot.end_us/1e6} s</figcaption>
      <video key={sample.id} controls playsInline preload="metadata" aria-label="Camera preview" src={`/api/artifacts/${sample.id}/video.mp4`}
        onError={()=>setSampleError(sample.id)} onLoadedData={()=>setSampleError("")}/></figure>}
    {sample&&sampleError===sample.id&&<p role="alert">This camera preview could not be played.</p>}
    {final&&<div className="camera-final"><h4>Review exact full camera edition</h4>
      <span className="badge">{approved?"Approved exact version":final.decision==="rejected"?"Rejected version":"Awaiting review"}</span>
      <video key={final.id} controls playsInline preload="metadata" aria-label="Current full camera edition"
        poster={`/api/artifacts/${final.id}/preview.png`} src={`/api/artifacts/${final.id}/video.mp4`}
        onError={()=>{setWatched("");setFinalError(final.id);}} onLoadedData={()=>setFinalError("")}/>
      {finalError===final.id&&<p className="error" role="alert">The full camera edition could not be played. Recheck the file before review.</p>}
      <a href={`/api/artifacts/${final.id}/captions.srt`} target="_blank" rel="noreferrer">Inspect camera edition captions</a>
      {!approved?<><label className="check"><input type="checkbox" checked={watched===final.id}
        disabled={busy||finalError===final.id} onChange={event=>setWatched(event.target.checked?final.id:"")}/>
        I watched this exact full camera edition and checked the picture, sync, captions and {job.local_audio?"local":"RSS"} audio.</label>
        </> : null}
      <YouTubePanel key={final.id} artifact={final} initialOpen destination={destination} requireDestination
        disabled={busy||outdated||held||finalError===final.id}
        beforeUpload={async()=>{if(!await flush())throw new Error("Save this episode before uploading");}}
        approval={approved?undefined:{watched:watched===final.id,onComplete:refresh}}/>
      {!approved?<><details><summary>Save locally instead</summary>
          <button className="quiet" disabled={busy||outdated||watched!==final.id||finalError===final.id}
            onClick={()=>decide(final,"approved")}>Approve for local export</button>
        </details>
        <button className="quiet" disabled={busy||final.decision==="rejected"} onClick={()=>decide(final,"rejected")}>
          Reject this camera version</button></>:
        <>
          <div className="toolbar"><button disabled={busy} onClick={()=>void action(async()=>{
            await flush();const value=await post<{directory:string;download_url:string}>(`/library/jobs/${job.id}/export`,{artifact_id:final.id});
            setExported({id:final.id,...value});
          })}>Export full camera edition locally</button>
          </div>
          {exported?.id===final.id&&<p role="status">Exported to <code>{exported.directory}</code>.{" "}
            <a href={exported.download_url} download>Download the approved camera MP4</a></p>}
        </>}
    </div>}
  </section>;
}

export default function CameraEdition({job,rows,busy,outdated,destination,action,flush,refresh,onAttached,onPrepare,onPlaceNames,task,setTask}:Props){
  const [status,setStatus]=useState<CameraStatus>(),[error,setError]=useState(""),[version,reload]=useState(0);
  const path=`/library/jobs/${job.id}/camera`;
  const active=job.tasks?.find(t=>t.status==="queued"||t.status==="running");
  const progress=taskState(job);
  const tracked=task&&job.tasks?.find(t=>t.id===task.id);
  useEffect(()=>{
    let active=true;
    async function read(){try{
      const current=await api<CameraStatus>(path);if(active){setStatus(current);setError("");}
    }catch(error){if(active){setStatus(undefined);setError(errorText(error));}}
    }
    const stop=pollWhileVisible(read,5000);
    return()=>{active=false;stop();};
  },[path,version,tracked?.status,job.source]);
  function invalidate(){setStatus(undefined);reload(v=>v+1);}
  const recording=status?.recording;
  const feed=job.audio_settings.show_key||job.episode.feed;
  const selectedTask=task?.recordingId===recording?.id?task:null;
  const pending=!!selectedTask&&!tracked&&busy;
  const disabled=busy||outdated||!!active||pending;
  const alignDisabled=busy||outdated||pending||!!job.tasks?.some(t=>
    ["queued","running"].includes(t.status)&&t.kind!=="transcript-refresh");
  function queue(label:string,request:()=>Promise<{task_id:string}>){
    if(!recording||(label==="Camera sync"?alignDisabled:disabled))return;
    void action(async()=>{
      const result=await request();setTask({id:result.task_id,label,recordingId:recording.id});
      await refresh();reload(v=>v+1);
    });
  }
  const previousSync=!selectedTask&&!status?.alignment&&job.tasks?.find(t=>t.kind==="camera-align");
  const failed=selectedTask&&tracked?tracked:previousSync;
  return <section className="camera-edition" aria-label="Camera edition">
    <header><p className="eyebrow">Optional output</p><h2>Camera edition</h2>
      <p>Pair a local recording with this episode. {job.local_audio?<>The local track <strong>{job.local_audio.name}</strong> is the master audio.</>:
        "The RSS track remains the master audio."}</p></header>
    {error&&<p className="error" role="alert">Cannot read camera status: {error}{" "}
      <button className="quiet" onClick={invalidate}>Retry camera status</button></p>}
    {!status&&!error&&<p role="status">Checking camera recording…</p>}
    {status&&<><section className="panel">
      <h3>{recording?recording.name:"No camera recording attached"}</h3>
      {recording&&<p>{time(recording.duration_us)} long{recording.capture_time&&` · Captured ${recording.capture_time}`}</p>}
      {status.state==="missing"&&<p className="warning" role="alert">Recording missing. Reconnect its disk or select the recording again.</p>}
      {status.state==="changed"&&<p className="warning" role="alert">Recording changed on disk. Select it again and verify its sync before rendering.</p>}
      <CameraPicker key={feed} feed={feed} rows={rows} disabled={disabled} action={action} replace={!!recording}
        beforeAttach={flush} onAttached={id=>{setTask(null);invalidate();onAttached(id);}}/>
      {recording&&<button className="quiet" disabled={disabled} onClick={()=>void action(async()=>{
        await post(`${path}/remove`,{recording_id:recording.id});setTask(null);invalidate();await refresh();
      })}>Remove camera recording</button>}
      {recording&&<p className="muted">Removing the link does not delete the local file or any preserved video.</p>}
    </section>
    {(active||pending)&&<div className="panel" role="status">
      <progress max="100" value={progress?.progress_percent??undefined} aria-label={progress?.stage||"Queued"}/>
      <p>{progress?.stage||selectedTask?.label||"Queued"}
        {progress&&progressDetail(progress)?` · ${progressDetail(progress)}`:""}</p>
      {progress?.message&&progress.message!==progress.stage&&<p>{progress.message}</p>}</div>}
    {recording&&failed&&["failed","cancelled","interrupted"].includes(failed.status)&&<p className="warning" role="alert">
      {selectedTask?.label||"Previous camera sync"} {failed.status}: {failed.message||"Try again after checking the recording."}</p>}
    {recording&&status.state==="ready"&&(!status.source_ready?<div className="panel"><h3>Prepare the {job.local_audio?"local audio":"RSS"} source first</h3>
      <p>The episode’s {job.local_audio?"selected":"original"} audio must be available locally before it can be matched to the recording.</p>
      <button className="quiet" onClick={onPrepare}>Open full episode preparation</button></div>:
      <><CameraSync key={recording.id} jobId={job.id} local={!!job.local_audio} recording={recording} duration={job.duration_us} disabled={alignDisabled}
          align={hint=>queue("Camera sync",()=>post(`${path}/align`,{recording_id:recording.id,...(hint!==undefined?{hint_us:hint}:{})}))}/>
        {status.alignment&&<div className="toolbar">
          <button className="quiet" disabled={busy||outdated} onClick={onPlaceNames}>
            {job.camera_positions?.state==="ready"?"Edit speaker placement":"Place speaker names"}
          </button>
          {job.camera_positions?.origin==="automatic"&&<small>Placed from short speaking samples</small>}
        </div>}
        {status.alignment?<CameraReview key={JSON.stringify([recording.id,status.alignment])}
          job={job} alignment={status.alignment} busy={disabled} outdated={outdated} destination={destination} action={action}
          flush={flush} refresh={refresh} render={(sample,start)=>queue(sample?"Camera preview":"Full camera render",async()=>{
            const saved=await flush();if(!saved)throw new Error("Save or reload this episode before rendering.");
            return post(`/jobs/${job.id}/render`,{output_id:"camera",revision:saved.revision,
              audio_revision:saved.audio_settings.show_revision,sample,...(sample?{sample_start_us:start}:{})});
          })}/>:<p className="muted">Camera preview and full rendering become available after verified sync.</p>}
      </>)}</>}
  </section>;
}
