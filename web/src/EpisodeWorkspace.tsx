import {lazy,Suspense,useEffect,useRef,useState} from "react";
import {api,Artifact,Job,post,ReadCache,SpeakerSummary,Status,time,withSourceVersion} from "./types";
import {pollWhileVisible} from "./visiblePolling";
import {useJobEditor} from "./useJobEditor";
import {Destination,EpisodeOutput,errorText,LibraryEpisode,Production,progressDetail,taskState} from "./libraryTypes";
import PreviewFirst from "./PreviewFirst";
import YouTubePanel from "./YouTubePanel";
import AudioSource from "./AudioSource";
import HostRecognitionStatus from "./HostRecognitionStatus";
import type {CameraTask} from "./CameraEdition";

const ReelsPanel=lazy(()=>import("./ReelsPanel"));
const CameraEdition=lazy(()=>import("./CameraEdition"));
const ProductionSettings=lazy(()=>import("./ProductionSettings"));
const SpeakerCorrections=lazy(()=>import("./SpeakerCorrections"));
const AdReview=lazy(()=>import("./AdReview"));

export default function EpisodeWorkspace({id,status,initialOutput="episode",openAudio=false,clipId,onBack,rows,onFeed,onOpenCamera}:{
  id:string;status?:Status;initialOutput?:EpisodeOutput;openAudio?:boolean;clipId?:string;onBack:()=>void;
  rows:LibraryEpisode[];onFeed:(feed:string)=>void;onOpenCamera:(id:string)=>void;
}) {
  const [error,setError]=useState(""),[busy,setBusy]=useState(false),[notice,setNotice]=useState("");
  const [output,setOutput]=useState(initialOutput),[review,setReview]=useState(false),[adjust,setAdjust]=useState(openAudio);
  const [sourceRevision,setSourceRevision]=useState(0),[settingsSaving,setSettingsSaving]=useState(false);
  const [watched,setWatched]=useState<string[]>([]),[history,setHistory]=useState(false);
  const [fullPlaybackError,setFullPlaybackError]=useState("");
  const [rights,setRights]=useState(false),[models,setModels]=useState(false),[destination,setDestination]=useState<Destination|null>(null);
  const [download,setDownload]=useState("");
  const [cameraTask,setCameraTask]=useState<CameraTask|null>(null);
  const [cameraStyleRequest,setCameraStyleRequest]=useState(0);
  const editor=useJobEditor(setError),job=editor.job;
  const audio=useRef<HTMLAudioElement>(null),auditionEnd=useRef(0);
  const live=useRef(true);
  const readCache=useRef<ReadCache<Job>>({});
  async function action(work:()=>Promise<void>){setBusy(true);setError("");setNotice("");
    try{await work();}catch(error){setError(errorText(error));}finally{setBusy(false);}}
  async function refresh() {
    const current=await api<Job>(`/jobs/${id}?editor=true`,{},readCache.current);
    if(live.current&&!editor.dirtyRef.current)editor.receive(current);
  }
  useEffect(()=>{
    live.current=true;let stopped=false,loaded=false;
    async function open(){
      try{
        const saved=await api<Job>(`/jobs/${id}?editor=true`,{},readCache.current);
        if(stopped)return;
        onFeed(saved.audio_settings.show_key||saved.episode.feed);
        const accepted=editor.load(saved);
        if(!accepted)return;
        loaded=true;
        const settings=await api<Production>(`/library/settings?scope=show&feed=${encodeURIComponent(saved.episode.feed)}`);
        if(!stopped)setDestination(settings.destination||null);
      }catch(error){if(!stopped)setError(errorText(error));}
    }
    const stop=pollWhileVisible(async()=>{
      if(!loaded){await open();return;}
      try{await refresh();}catch(error){if(!stopped)setError(errorText(error));}
    },2500);
    return()=>{stopped=true;live.current=false;stop();audio.current?.pause();};
  },[id]);
  const awaitingSource=!!job&&job.revision<sourceRevision;
  useEffect(()=>{
    const player=audio.current;
    return ()=>{auditionEnd.current=0;if(player){player.pause();player.removeAttribute("src");player.load();}};
  },[job?.id,job?.source_hash,output,awaitingSource]);
  useEffect(()=>{
    setWatched([]);setReview(false);setDownload("");setCameraTask(null);setFullPlaybackError("");
  },[job?.source_hash]);
  useEffect(()=>{if(output==="reels"&&clipId&&job)requestAnimationFrame(()=>{
    document.getElementById(`reel-${clipId}`)?.scrollIntoView({block:"start"});
  });},[output,clipId,job?.id]);
  const active=job?.tasks?.find(task=>["queued","running"].includes(task.status));
  const progress=job?taskState(job):undefined;
  const editable=!active||["render","voice-reference","voice-match","transcript-refresh","camera-positions"].includes(active.kind)||
    active.kind==="workflow"&&["preview","ready","held"].includes(job?.workflow?.phase||"");
  const final=job?.artifacts?.find(artifact=>artifact.snapshot.output_id==="episode"&&!artifact.sample&&!artifact.stale);
  const readiness=job?.speaker_readiness;
  const held=readiness&&!readiness.ready;
  async function renderFinal(){
    const saved=await editor.flush();if(!saved)return;
    if(saved.library_item&&["held","failed"].includes(saved.library_item.status)){
      await post(`/batch/${saved.library_item.id}/${saved.library_item.status==="held"?"release":"retry"}`);
      setNotice("Episode released for preparation under its existing consent. No new publishing authority was added.");
      await refresh();return;
    }
    await post(`/jobs/${id}/render`,{revision:saved.revision,audio_revision:saved.audio_settings.show_revision,
      output_id:"episode",sample:false});setReview(true);await refresh();
  }
  async function resume(){
    const saved=await editor.flush();if(!saved)return;
    await post(`/jobs/${id}/workflow`,{revision:saved.revision,
      rights_confirmed:rights||saved.show_profile?.rights_confirmed,model_consent:models});
    await refresh();
  }
  async function decide(artifact:Artifact,decision:string){
    await editor.flush();
    await post(`/artifacts/${artifact.id}/decision`,{decision,note:"Reviewed in the episode workspace"});
    await refresh();
  }
  async function exportFinal(){
    if(!final)return;await editor.flush();
    const result=await post<{directory:string;download_url:string}>(`/library/jobs/${id}/export`,{artifact_id:final.id});
    setNotice(`Only this approved full episode exported locally: ${result.directory}`);setDownload(result.download_url);
  }
  function play(group:SpeakerSummary){
    const sample=group.samples.find(sample=>!sample.overlap)||group.samples[0];
    if(sample)playRange(sample.start_us,sample.end_us);
  }
  function playRange(start:number,end:number){
    if(!audio.current||!job)return;
    audio.current.currentTime=Math.max(0,start)/1e6;auditionEnd.current=Math.min(job.duration_us,end)/1e6;
    void audio.current.play().catch(error=>setError(`Playback: ${errorText(error)}`));
  }
  if(!job)return <section className="panel"><button className="quiet" onClick={onBack}>Back to library</button>
    {error?<p role="alert" className="error">{error}</p>:<p role="status">Opening this episode...</p>}
    {error&&<button onClick={()=>location.reload()}>Reload episode</button>}</section>;
  if(awaitingSource)return <section className="panel"><p role="status">Audio source changed. Refreshing the episode before editing…</p>
    {error&&<p role="alert" className="error">{error}</p>}
    <button className="quiet" disabled={busy} onClick={()=>void action(refresh)}>Retry episode refresh</button></section>;
  const canStart=!job.show_profile?.rights_confirmed&&!rights;
  const needsPreparation=!job.source||!job.cues.length;
  function chooseOutput(next:EpisodeOutput){
    setOutput(next);setNotice("");setDownload("");
    const params=new URLSearchParams(location.hash.slice(1));params.set("episode",id);params.set("output",next);
    if(next!=="reels")params.delete("clip");
    window.history.replaceState(null,"",`${location.pathname}${location.search}#${params}`);
  }
  return <article className="episode-workspace">
    <button className="quiet back-link" disabled={busy} onClick={()=>void action(async()=>{
      await editor.flush();audio.current?.pause();onBack();
    })}>Back to episode library</button>
    <div className="section-heading"><div><p className="eyebrow">{job.episode.episode_header||"Publication date unavailable"}</p>
      <h1>{job.title}</h1></div><span className="save-state" role="status">
      {editor.saving?"Saving edits...":editor.failed?"Edits not saved":editor.dirty?"Unsaved edits":"Saved locally"}</span></div>
    {error&&<p role="alert" className="error">{error}</p>}
    {notice&&<p role="status" className="success">{notice}{download&&<> <a href={download} download>Download the reviewed MP4</a></>}</p>}
    {editor.failed&&<div className="toolbar">
      <button onClick={()=>void action(async()=>{await editor.flush();})}>Retry saving</button>
      <button className="quiet" onClick={()=>{const file=new Blob([JSON.stringify(job,null,2)],{type:"application/json"});
        const url=URL.createObjectURL(file),link=document.createElement("a");link.href=url;link.download="episode-draft.json";
        link.click();URL.revokeObjectURL(url);}}>Download unsaved draft</button>
      <button className="quiet" onClick={()=>void action(async()=>{
        editor.load(await api<Job>(`/jobs/${id}?editor=true`),true);
      })}>Discard browser draft and reload saved episode</button>
    </div>}
    <nav className="output-tabs" aria-label="Episode outputs">
      <button disabled={busy} aria-pressed={output==="episode"} onClick={()=>chooseOutput("episode")}>Full episode <small>YouTube / 16:9</small></button>
      <button disabled={busy} aria-pressed={output==="reels"} onClick={()=>chooseOutput("reels")}>Reels <small>Instagram / 9:16 export</small>
        <span className="count">{job.clips.filter(clip=>!clip.rejected).length}</span></button>
      <button disabled={busy} aria-pressed={output==="camera"} onClick={()=>chooseOutput("camera")}>Camera edition <small>Optional / 16:9</small></button>
    </nav>
    {output==="episode"&&held&&<div className="voice-review-prompt" role="status">Voice review needed
      <button className="quiet" aria-controls="episode-voice-review" onClick={()=>{
        const target=document.getElementById("episode-voice-review");target?.scrollIntoView({block:"start"});target?.focus({preventScroll:true});
      }}>Review voices</button></div>}
    {output==="episode"&&held&&<HostRecognitionStatus job={job} disabled={busy||!!active||!editable}
      action={action} receive={editor.receive}/>}
    {output==="camera"?<Suspense fallback={<p role="status">Opening camera edition…</p>}>
      <CameraEdition key={job.source_hash} job={job} rows={rows} busy={busy} outdated={editor.dirty||editor.saving||editor.failed} destination={destination}
        onPlaceNames={()=>{chooseOutput("episode");setAdjust(true);setCameraStyleRequest(value=>value+1);}}
        action={action} flush={editor.flush} refresh={refresh} task={cameraTask} setTask={setCameraTask}
        onPrepare={()=>chooseOutput("episode")} onAttached={next=>{
          if(next===id)void refresh().catch(error=>setError(errorText(error)));else onOpenCamera(next);
        }}/>
      <button className="quiet" aria-expanded={history} onClick={()=>setHistory(!history)}>Rendered version history</button>
    </Suspense>:output==="reels"?<Suspense fallback={<p role="status">Opening Reels...</p>}><ReelsPanel key={job.source_hash} job={job} busy={busy}
      action={action} flush={editor.flush} receive={editor.receive}/></Suspense>:<div className={`workspace-grid${held?" needs-voice-review":""}`}>
      <div>
        {final&&review&&<section className="panel full-review"><h2>Review exact full video</h2>
          <span className="badge">{final.decision==="approved"?"Approved exact version":"Awaiting your review"}</span>
          <video key={final.id} controls preload="metadata" playsInline aria-label="Current full episode video"
            src={`/api/artifacts/${final.id}/video.mp4`} poster={`/api/artifacts/${final.id}/preview.png`}
            onLoadedData={()=>setFullPlaybackError("")}
            onError={()=>{
              setFullPlaybackError(final.id);setWatched(previous=>previous.filter(id=>id!==final.id));
              setError("This full video could not be played. Check the launcher and version history before approving or exporting.");
            }}/>
          <p className="muted">Current encoded landscape file. Samples and Reels have independent review decisions.</p>
          <a href={`/api/artifacts/${final.id}/captions.srt`} target="_blank" rel="noreferrer">Inspect final captions</a>
        </section>}
        <PreviewFirst key={`preview:${job.source_hash}`} job={job} status={status} busy={busy} editable={editable} outdated={editor.dirty||editor.saving}
          managed hidePlayer={!!final&&review} change={editor.change} action={action} flush={editor.flush}
          receive={editor.receive} play={play} playRange={playRange} renderFinal={()=>void action(renderFinal)} resume={()=>void action(resume)}
          refreshPreview={()=>void action(async()=>{const saved=await editor.flush();if(saved)
            editor.receive(await post<Job>(`/jobs/${id}/preview`,{revision:saved.revision}));})}/>
        <audio key={job.source_hash} ref={audio} preload="none" src={job.source?withSourceVersion(`/api/jobs/${id}/source`,job.source_hash):undefined}
          controls aria-label={job.local_audio?"Listen to local episode audio":"Listen to original episode"}
          onTimeUpdate={()=>{if(audio.current&&auditionEnd.current&&audio.current.currentTime>=auditionEnd.current){
            audio.current.pause();auditionEnd.current=0;}}}/>
      </div>
      {(!held||active)&&<aside className="episode-next panel" aria-label="Next episode action">
        <p className="eyebrow">Full episode</p>
        <h2>{active?progress?.stage:
          final?.decision==="approved"?"Approved full video":final?"Ready for your review":
          needsPreparation?"Prepare your episode":"Ready to prepare full video"}</h2>
        {job.library_item?.origin==="daily"&&["held","failed"].includes(job.library_item.status)&&<>
          <p className="warning">This episode belongs to your previously authorized private-publishing policy.
            Resuming it keeps that existing policy, not a new upload permission.</p>
          <button className="quiet" disabled={busy} onClick={()=>void action(async()=>{
            await post(`/jobs/${id}/cancel`);await refresh();
          })}>Stop this item's policy and keep it local</button>
        </>}
        {active&&progress?<><progress max="100" value={progress.progress_percent??undefined} aria-label={progress.stage}/>
          <p role="status">{progressDetail(progress)||progress.stage}</p>
          {progress.message&&progress.message!==progress.stage&&<p>{progress.message}</p>}
          <button className="quiet" disabled={busy} onClick={()=>void action(async()=>{
            await post(`/jobs/${id}/cancel`);await refresh();
          })}>Stop current task</button></>:final?<>
          {!review&&final.decision!=="approved"?<><p>Watch the current full video before approving it.</p>
            <button disabled={busy} onClick={()=>setReview(true)}>Review full video</button></>:<>
            {final.decision!=="approved"&&<label className="check"><input type="checkbox" checked={watched.includes(final.id)}
              disabled={busy||fullPlaybackError===final.id}
              onChange={event=>setWatched(event.target.checked?[final.id]:[])}/>
              I watched this exact full video and checked captions, speakers and audio.</label>}
            <YouTubePanel key={final.id} artifact={final} initialOpen destination={destination} requireDestination
              disabled={busy||editor.dirty||editor.saving||editor.failed||fullPlaybackError===final.id}
              beforeUpload={async()=>{if(!await editor.flush())throw new Error("Save this episode before uploading");}}
              approval={final.decision==="approved"?undefined:{watched:watched.includes(final.id),onComplete:refresh}}/>
            {final.decision==="approved"?<button className="quiet" disabled={busy} onClick={()=>void action(exportFinal)}>
              Export full episode locally</button>:<>
              <details><summary>Save locally instead</summary>
                <button className="quiet" disabled={busy||!watched.includes(final.id)||editor.dirty||editor.saving||
                  editor.failed||fullPlaybackError===final.id} onClick={()=>void action(()=>decide(final,"approved"))}>
                  Approve for local export</button>
              </details>
              <button className="quiet" disabled={busy} onClick={()=>void action(()=>decide(final,"rejected"))}>Reject this version</button>
            </>}
          </>}
        </>:needsPreparation?<>
          <p>Local transcription, voice grouping and an encoded preview. No account or media upload.</p>
          {!job.show_profile?.rights_confirmed&&<label className="check"><input type="checkbox" checked={rights}
            onChange={event=>setRights(event.target.checked)}/>I have permission to adapt this podcast and artwork.</label>}
          {(!status?.model_ready||!status?.speaker_model_ready)&&<label className="check"><input type="checkbox" checked={models}
            onChange={event=>setModels(event.target.checked)}/>Allow the one-time public speech/voice model download (about 550 MB).</label>}
          <button disabled={busy||canStart} onClick={()=>void action(resume)}>Prepare locally</button>
        </>:<><p>Check voices and words, then prepare the full landscape video for a separate review.</p>
          <button disabled={busy||editor.failed} onClick={()=>void action(renderFinal)}>Prepare full video for review</button></>}
        {final&&(review||final.decision==="approved")&&<button className="quiet" onClick={()=>setReview(!review)}>
          {review?"Back to current preview":"Review full video"}</button>}
      </aside>}
    </div>}
    {(output==="episode"||output==="camera")&&job.source&&<Suspense fallback={null}>
      <AdReview key={job.source_hash} job={job} disabled={busy||!editable} flush={editor.flush} refresh={refresh}/>
    </Suspense>}
    {output==="episode"&&<div className="toolbar episode-tools">
      <button className="quiet" disabled={busy} aria-expanded={adjust} onClick={()=>setAdjust(!adjust)}>Episode adjustments</button>
      <button className="quiet" aria-expanded={history} onClick={()=>setHistory(!history)}>Rendered version history</button>
    </div>}
    {adjust&&output==="episode"&&<div className="panel">
      <p className="muted">Inherited podcast settings unless explicitly overridden.</p>
      {held&&job.library_item?.origin==="daily"&&["held","failed"].includes(job.library_item.status)&&<div className="policy-recovery">
        <p className="warning">This episode has a previously authorized private-publishing policy.
          To change its audio, first stop this item's policy and keep it local.</p>
        <button className="quiet" disabled={busy} onClick={()=>void action(async()=>{
          await post(`/jobs/${id}/cancel`);await refresh();
        })}>Stop this item's policy and keep it local</button>
      </div>}
      <AudioSource job={job} disabled={busy||settingsSaving||editor.saving||editor.failed} dirty={editor.dirty}
        focusOnOpen={openAudio} action={action} flush={editor.flush} refresh={refresh} onChanged={async(revision,message)=>{
          setSourceRevision(revision);setNotice(message);setDownload("");audio.current?.pause();
          try{await refresh();}catch(reason){setError(`Could not refresh the changed episode: ${errorText(reason)}`);}
        }}/>
      <label>Episode title<input value={job.title} maxLength={200} disabled={!editable||busy}
        onChange={event=>editor.change({title:event.target.value})}/></label>
      <Suspense fallback={<p>Loading adjustments...</p>}>
        <ProductionSettings scope="episode" feed={job.episode.feed} job={job} beforeSave={editor.flush} onChange={refresh}
          disabled={busy} onSavingChange={setSettingsSaving} cameraStyleRequest={cameraStyleRequest}/>
        <SpeakerCorrections key={job.source_hash} job={job} disabled={!editable||busy} change={editor.change}
          flush={editor.flush} receive={editor.receive} action={action}/>
      </Suspense></div>}
    {history&&<section className="panel"><h2>Preserved rendered history</h2>
      <p className="muted">Older files remain unchanged. A saved approval does not make an old or stale file current.</p>
      {job.artifacts?.map(artifact=><details key={artifact.id}><summary>{artifact.snapshot.output_id==="camera"?"Camera edition":
        artifact.snapshot.output_id==="episode"?"Full episode (waveform)":"Reel"}
        {" · "}{artifact.sample?"Sample":artifact.decision}{" · "}{artifact.stale?"out of date":"current"}
        {" · "}{time(artifact.snapshot.start_us)}–{time(artifact.snapshot.end_us)}</summary>
        <a href={`/api/artifacts/${artifact.id}/video.mp4`} target="_blank" rel="noreferrer">Open this preserved video</a>
      </details>)}
    </section>}
  </article>;
}
