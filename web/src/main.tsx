import React, {useEffect, useRef, useState} from "react";
import {createRoot} from "react-dom/client";
import {api, post, time, seconds, newId, hasConfirmedPhoto, Job, JobSummary, Feed, Status, Cue, Clip, Artifact, SpeakerSummary, ShowProfile, Numbering, classicVisual} from "./types";
import "./style.css";
import VisualControls from "./VisualControls";
import CoverColors from "./CoverColors";
import AudioControls from "./AudioControls";
import {useJobEditor} from "./useJobEditor";
import {useSpeakerAudition} from "./useSpeakerAudition";
import PreviewFirst from "./PreviewFirst";
import YouTubePanel from "./YouTubePanel";
import BatchPanel from "./BatchPanel";
import NumberingSettings from "./NumberingSettings";

function App() {
  const [jobsLoaded, setJobsLoaded] = useState(false);
  const [jobsError,setJobsError]=useState("");
  const [statusError,setStatusError]=useState("");
  const [checkingStatus,setCheckingStatus]=useState(true);
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [status, setStatus] = useState<Status>();
  const [feed, setFeed] = useState<Feed>();
  const [url, setUrl] = useState("https://www.spreaker.com/show/5817649/episodes/feed");
  const [rights, setRights] = useState(false);
  const [language, setLanguage] = useState("en");
  const [selectedEpisodes,setSelectedEpisodes]=useState<Record<number,string>>({});
  const [loadedFeedUrl,setLoadedFeedUrl]=useState("");
  const [feedRightsSaved,setFeedRightsSaved]=useState(false);
  const [modelConsent,setModelConsent]=useState(false);
  const [fineTune,setFineTune]=useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const editor=useJobEditor(setError);
  const {job,dirty,saving,dirtyRef}=editor;
  const [tab, setTab] = useState("studio");
  const [showHistory, setShowHistory] = useState(false);
  const [clock, setClock] = useState(0);
  const [excerptStart, setExcerptStart] = useState(0);
  const [excerptEnd, setExcerptEnd] = useState(60);
  const [manualText, setManualText] = useState("");
  const [promptText, setPromptText] = useState("");
  const [speakerFilter, setSpeakerFilter] = useState("all");
  const [turnLimit, setTurnLimit] = useState(50);
  const [cueLimit,setCueLimit]=useState(50);
  const [mergeTargets, setMergeTargets] = useState<Record<string,string>>({});
  const [portraitRights,setPortraitRights]=useState<Record<string,boolean>>({});
  const [portraitErrors,setPortraitErrors]=useState<Record<string,string>>({});
  const [otherVoices,setOtherVoices]=useState(false);
  const [corrections,setCorrections]=useState(false);
  const [sampleStart,setSampleStart]=useState(0);
  const [sampleLength,setSampleLength]=useState(10);
  const [sampleMessage,setSampleMessage]=useState("");
  const sampleCustomized=useRef(false);
  const sampleStartRef=useRef(0);sampleStartRef.current=sampleStart;
  const programmedSeek=useRef(false);
  const audio = useRef<HTMLAudioElement>(null);
  const audition=useSpeakerAudition();
  const clipEnd = useRef<number | undefined>(undefined);
  const selectedJob = useRef<string | undefined>(undefined);

  async function action(run: () => Promise<void>) {
    setError(""); setBusy(true);
    try { await run(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }

  async function loadJobs() {
    try {setJobs(await api<JobSummary[]>("/jobs?summary=true"));setJobsError("");}
    catch(error) {setJobsError(error instanceof Error?error.message:String(error));}
    finally {setJobsLoaded(true);}
  }

  async function loadStatus() {
    setCheckingStatus(true);setStatusError("");
    try {setStatus(await api<Status>("/status"));}
    catch(error) {setStatusError(error instanceof Error?error.message:String(error));}
    finally {setCheckingStatus(false);}
  }

  async function refresh(id = selectedJob.current) {
    const listing=loadJobs();
    try {
      if(id && !dirtyRef.current) {
        const current=await api<Job>(`/jobs/${id}?editor=true`);
        if(selectedJob.current===id && !dirtyRef.current)editor.receive(current);
      }
    } finally {await listing;}
  }

  useEffect(() => {
    void loadStatus();
    void loadJobs();
  }, []);

  useEffect(() => {
    if (!jobsLoaded) return;
    let stopped=false;
    let timer:ReturnType<typeof setTimeout>;
    async function poll() {
      try {await refresh();}
      catch(error) {setError(error instanceof Error?error.message:String(error));}
      finally {if(!stopped)timer=setTimeout(()=>void poll(),2000);}
    }
    timer=setTimeout(()=>void poll(),2000);
    return () => {stopped=true;clearTimeout(timer);};
  }, [jobsLoaded]);

  useEffect(()=>{
    if(job?.workflow?.phase && !checkingStatus && (!status?.model_ready || !status?.speaker_model_ready))
      void loadStatus();
  },[job?.workflow?.phase]);

  function change(update: Partial<Job>) {
    editor.change(update);setNotice("");
  }

  async function open(id: string) {
    await editor.flush();
    audition.stop();
    selectedJob.current = id;
    const saved=await api<Job>(`/jobs/${id}?editor=true`);
    editor.load(saved);
    setTab("studio");setFineTune(false); setClock(0); clipEnd.current = undefined;
    setSpeakerFilter("all");setTurnLimit(50);setMergeTargets({});
    setCueLimit(50);
    setPortraitRights({});
    setPortraitErrors({});
    setOtherVoices(false);setCorrections(false);sampleCustomized.current=false;
    if(saved.workflow?.auto_preview)
      editor.receive(await post<Job>(`/jobs/${id}/preview`,{revision:saved.revision}));
    try {
      const window=await api<{start_us:number;end_us:number}>(`/jobs/${id}/sample-window`);
      setSampleStart(window.start_us);sampleStartRef.current=window.start_us;
      setSampleMessage("Starts at detected speech; scrub or enter a different moment.");
      if(audio.current?.readyState){programmedSeek.current=true;audio.current.currentTime=window.start_us/1e6;}
    } catch(error) {
      setSampleStart(0);sampleStartRef.current=0;setSampleMessage(
        error instanceof Error?error.message:String(error));
    }
  }

  async function save() {
    await editor.flush();await refresh();
  }

  async function refreshPreview() {
    const saved=await editor.flush();if(!saved)return;
    editor.receive(await post<Job>(`/jobs/${saved.id}/preview`,{revision:saved.revision}));
  }

  async function numberingChanged(value:Numbering,changedFeed:string) {
    setFeed(previous=>previous?.episodes[0]?.feed===changedFeed?{...previous,numbering:value,episodes:previous.episodes.map(episode=>{
      if(episode.episode_number_source!=="local"||episode.local_episode_number==null)return episode;
      const number=episode.local_episode_number+value.offset;
      return {...episode,episode_number:number,
        episode_header:episode.episode_header?.replace(/^Episode \d+/,`Episode ${number}`)};
    })}:previous);
    if(job) {
      if(job.workflow?.auto_preview&&job.episode.feed===changedFeed)await refreshPreview();
      else await refresh();
    }
  }

  function seek(us: number, end?: number) {
    setSampleStart(us);sampleStartRef.current=us;sampleCustomized.current=true;
    if (end && end-us>=1e6 && end-us<=30e6) setSampleLength((end-us)/1e6);
    if (audio.current) {
      audio.current.currentTime = us / 1e6;
      clipEnd.current = end === undefined ? undefined : end / 1e6;
      void audio.current.play().catch(e => setError(`Playback: ${String(e)}`));
    }
  }

  function updateCue(index: number, update: Partial<Cue>) {
    if (job) change({cues:job.cues.map((c,i) => i === index ? {...c, ...update} : c)});
  }

  function updateClip(index: number, update: Partial<Clip>) {
    if (job) change({clips:job.clips.map((c,i) => i === index ? {...c, ...update} : c)});
  }

  async function startSelection() {
    await editor.flush();
    const episodes=Object.entries(selectedEpisodes).map(([index,url])=>({...feed!.episodes[Number(index)],url}));
    if(episodes.length===1){
      const created=await post<Job>("/jobs",{episode:episodes[0],rights_confirmed:rights,language,
        prepare:true,model_consent:modelConsent});
      await refresh();await open(created.id);
    }else{
      await post("/batch",{episodes,rights_confirmed:rights,language});
      setNotice(`${episodes.length} episodes queued for local full-video review. This does not authorize uploading.`);
      await refresh();
    }
  }

  async function render(output: string, sample: boolean) {
    const saved=await editor.flush();if(!saved)return;
    let start=sampleStart;
    if (sample && !sampleCustomized.current) {
      start=(await api<{start_us:number}>(`/jobs/${saved.id}/sample-window?output_id=${output}`)).start_us;
      setSampleStart(start);sampleStartRef.current=start;
      if(audio.current){programmedSeek.current=true;audio.current.currentTime=start/1e6;}
    }
    await post(`/jobs/${saved.id}/render`, {output_id:output, sample, revision:saved.revision,
      audio_revision:saved.audio_settings.show_revision,
      ...(sample?{sample_start_us:start,sample_duration_us:Math.round(sampleLength*1e6)}:{})});
    setTab("review");
    if(!sample)setFineTune(true);
    await refresh();
  }

  const active = job?.tasks?.find(t => ["queued","running"].includes(t.status));
  const disabled = busy || !!active;
  const editable=!active || active.kind==="render" || (active.kind==="workflow" &&
    ["preview","ready"].includes(job?.workflow?.phase || ""));
  const needsSave = busy;
  const currentCue = job?.cues.find(c => c.start_us <= clock && c.end_us > clock);
  const uncertainTurn = (turn: {id:string;start_us:number;end_us:number;speaker_id:string}) =>
    !turn.speaker_id || turn.end_us-turn.start_us<1e6 || !!job?.speaker_turns?.some(other=>
      other.id!==turn.id && other.speaker_id!==turn.speaker_id &&
      other.start_us<turn.end_us && other.end_us>turn.start_us);
  const visibleTurns = job?.speaker_turns?.filter(t => speakerFilter === "all" ||
    (speakerFilter === "unknown" ? !t.speaker_id : speakerFilter === "uncertain" ?
      uncertainTurn(t) : t.speaker_id === speakerFilter)) || [];
  return <div className="studio">
    <header className="topbar">
      <div className="wordmark"><strong>RSS2Vid <span>Studio</span></strong><small>LOCAL REVIEW &amp; PUBLISHING</small></div>
      <div className="privacy"><span className="dot" /> Local creation. You control publishing.</div>
    </header>
    <div className="banner" aria-live="polite">
      {error && <div role="alert" className="error">{error}</div>}
      {notice && <div className="success">{notice}</div>}
    </div>
    <div className="shell">
      <aside className="sidebar">
        <h2>Episode library</h2><p className="muted">Pick a recording. Map voices. See your video.</p>
        <div className="resource">{checkingStatus?"Checking local setup...":status?`${status.free_gib} GiB free`:"Local setup check unavailable"}
          {status && <><br />{status.model_ready ? "Local speech model ready" : "Speech model not installed"}</>}
          {status?.error && <p className="error">{status.error}</p>}
          {statusError && <p role="alert" className="error">{statusError}</p>}
          {statusError && <button disabled={checkingStatus} onClick={()=>void loadStatus()}>Retry setup checks</button>}
        </div>
        <label>RSS feed<input value={url} onChange={e=>setUrl(e.target.value)} type="url" /></label>
        <button disabled={busy} onClick={()=>void action(async()=>{
          const next=await post<Feed>("/feed",{url});setFeed(next);setSelectedEpisodes({});
          const selectedFeed=next.episodes[0]?.feed || url;setLoadedFeedUrl(selectedFeed);
          const profile=await api<ShowProfile>(`/show-profile?feed=${encodeURIComponent(selectedFeed)}`);
          setRights(profile.rights_confirmed);setFeedRightsSaved(profile.rights_confirmed);
        })}>
          Load episode list
        </button>
        {feed && <div className="feed"><h3>{feed.show}</h3>
          {!job&&feed.numbering&&<NumberingSettings feed={loadedFeedUrl} settings={feed.numbering}
            disabled={busy} beforeSave={editor.flush} onChange={value=>numberingChanged(value,loadedFeedUrl)}/>}
          {!feedRightsSaved && <label className="check"><input type="checkbox" checked={rights} onChange={e=>setRights(e.target.checked)} />
            I have permission to adapt this podcast's recordings and artwork. Remember for this feed.</label>}
          {(!status?.model_ready || !status?.speaker_model_ready) && <label className="check"><input type="checkbox"
            checked={modelConsent} onChange={e=>setModelConsent(e.target.checked)}/>
            Allow a one-time public local speech/voice model download (about 550 MB). No account or audio upload.</label>}
          <details><summary>Recording language</summary><label>Language code<input value={language} maxLength={3}
            onChange={e=>setLanguage(e.target.value)}/></label></details>
          <p className="muted">Select one for an automatic preview, or several for a local review batch.</p>
          <button disabled={!rights || busy || !Object.keys(selectedEpisodes).length ||
            ((!status?.model_ready || !status?.speaker_model_ready) &&
              (Object.keys(selectedEpisodes).length>1 || !modelConsent))}
            onClick={()=>void action(startSelection)}>{Object.keys(selectedEpisodes).length>1?"Queue local batch":"Start preview"}</button>
          {Object.keys(selectedEpisodes).length>1 && (!status?.model_ready || !status?.speaker_model_ready) &&
            <p className="muted">First-time setup: start one preview with model-download consent, then queue a batch.</p>}
          {feed.episodes.map((episode,i)=><article key={i} className="episode-choice">
            <label className="check"><input type="checkbox" aria-label={`Select ${episode.title}`}
              checked={selectedEpisodes[i]!==undefined} disabled={busy || !episode.enclosures.length}
              onChange={event=>setSelectedEpisodes(previous=>{
                const next={...previous};if(event.target.checked)next[i]=episode.enclosures[0].url;else delete next[i];return next;
              })}/>{episode.title}</label>
            <p className="muted">{episode.episode_header||episode.date||"Date unavailable"}{
              episode.episode_number_source==="local"?" (local number)":""}</p>
            <details><summary>Episode details</summary>
            <p>{episode.date}</p><p>{episode.description}</p>
            {episode.enclosures.length === 0 && <p>No supported audio enclosure.</p>}
            {episode.enclosures.length>1 && <label>Audio enclosure<select value={selectedEpisodes[i] || episode.enclosures[0].url}
              onChange={event=>setSelectedEpisodes({...selectedEpisodes,[i]:event.target.value})}>
              {episode.enclosures.map(enclosure=><option key={enclosure.url} value={enclosure.url}>
                {new URL(enclosure.url,location.origin).hostname} / {enclosure.type}</option>)}</select></label>}
          </details></article>)}
        </div>}
        <h3>Your projects</h3>
        {!jobsLoaded && <p role="status">Loading project list...</p>}
        {jobsError && <><p role="alert" className="error">{jobsError}</p>
          <button onClick={()=>void loadJobs()}>Retry project list</button></>}
        <nav className="projects">{jobs.map(j=><button key={j.id} className={j.id===job?.id?"chosen":""}
          disabled={busy} onClick={()=>void action(()=>open(j.id))}>
          {j.title}<small>{j.stage} / {time(j.duration_us)}</small>
        </button>)}</nav>
        <details className="account-settings"><summary>Publishing settings</summary><YouTubePanel /></details>
      </aside>
      <main>
        {!job ? <section className="empty">
          <div className="eyebrow">RECORDING TO REVIEW</div><h1>Your voice.<br />A polished video.<br />Your final say.</h1>
          <p>Choose an RSS episode to create a landscape video and selected vertical clips.
            Transcription and rendering stay on this computer.</p>
          <div className="steps"><span>01 Choose</span><span>02 Match voices</span><span>03 Preview</span></div>
        </section> : <>
          <section className="episode-header"><div className="eyebrow">{job.stage} / {time(job.duration_us)} / revision {job.revision}</div>
            <h1>{job.title}</h1>
            <p>{job.episode.episode_header||job.episode.date||"Date unavailable"}{
              job.episode.episode_number_source==="local"?" (local number)":""}</p>
            {job.episode.metadata_notice&&<p role="status">{job.episode.metadata_notice}</p>}
            {job.numbering&&<NumberingSettings feed={job.episode.feed} settings={job.numbering}
              disabled={busy||saving} beforeSave={editor.flush} onChange={value=>numberingChanged(value,job.episode.feed)}/>}
            <div className="toolbar">
              <span role="status" aria-label="Save status">{saving?"Saving...":dirty?editor.failed?"Edits not saved":"Unsaved edits":"Saved automatically"}</span>
              {editor.failed && <button disabled={busy} onClick={()=>void action(save)}>Retry save</button>}
              {dirty && editor.failed && <button className="quiet" onClick={()=>{
                const blob=new Blob([JSON.stringify(job,null,2)],{type:"application/json"});
                const url=URL.createObjectURL(blob),link=document.createElement("a");
                link.href=url;link.download="rss2vid-unsaved-edits.json";link.click();URL.revokeObjectURL(url);
              }}>Download unsaved edits</button>}
              <button className="quiet" disabled={busy} onClick={()=>void action(async()=>{
                if (dirty && !window.confirm("Discard your unsaved local edits and reload the saved version?"))return;
                const saved=await api<Job>(`/jobs/${job.id}?editor=true`);
                editor.load(saved,true);
                if(saved.workflow?.auto_preview)
                  editor.receive(await post<Job>(`/jobs/${saved.id}/preview`,{revision:saved.revision}));
                setError("");setNotice("Reloaded saved version.");
              })}>Reload saved version</button>
            </div>
          </section>
          {job.tasks?.filter((task,index)=>["queued","running"].includes(task.status) ||
            index===0 && ["failed","interrupted"].includes(task.status)).map(task=><div key={task.id} className="task">
            <div><strong>{task.kind}</strong> / {task.status}<span>{task.message}</span></div>
            {["queued","running"].includes(task.status) ? <>
              <progress max={1} value={task.progress} />
              <button className="quiet" disabled={busy} onClick={()=>void action(async()=>{await post(`/jobs/${job.id}/cancel`);await refresh();})}>Cancel</button>
            </> : ["failed","interrupted","cancelled"].includes(task.status) &&
              <button disabled={disabled || dirty} onClick={()=>void action(async()=>{await post(`/jobs/${job.id}/retry/${task.id}`);await refresh();})}>Retry stage</button>}
          </div>)}
          <audio data-speaker-audition ref={audition.audio} hidden preload="none" />
          <PreviewFirst key={job.id} job={job} status={status} busy={busy} editable={editable}
            outdated={dirty || saving} refreshPreview={()=>void action(refreshPreview)}
            action={action} flush={editor.flush} receive={editor.receive} change={change}
            play={group=>{
              const sample=group.samples[0];if(!sample)return;audio.current?.pause();
              audition.play(job.id,group.id,`${group.id}:${sample.turn_id}`,sample.start_us,sample.end_us);
            }} renderFinal={()=>void action(()=>render("episode",false))}
            resume={(rights_confirmed,model_consent)=>void action(async()=>{
              const saved=await editor.flush();if(!saved)return;
              editor.receive(await post<Job>(`/jobs/${saved.id}/workflow`,{revision:saved.revision,rights_confirmed,model_consent}));
              setStatus(await api<Status>("/status"));
            })}/>
          {audition.state && <p role={audition.state.phase==="error"?"alert":"status"}>
            {audition.state.phase==="error"?audition.state.error:audition.state.phase==="playing"?"Playing voice sample":""}
            {["loading","playing"].includes(audition.state.phase) && <button className="quiet" onClick={audition.stop}>Stop voice sample</button>}</p>}
          <details className="fine-tune" open={fineTune} onToggle={event=>setFineTune(event.currentTarget.open)}>
          <summary>Fine tune look, audio, clips and review</summary>
          <details><summary>Advanced preparation tools</summary><div className="toolbar">
            {!job.source && <button disabled={disabled} onClick={()=>void action(async()=>{
              await post(`/jobs/${job.id}/prepare/download`);await refresh();
            })}>Download selected audio</button>}
            {job.source && <button disabled={disabled || !status?.model_ready || dirty} onClick={()=>void action(async()=>{
              await post(`/jobs/${job.id}/prepare/transcribe`);await refresh();
            })}>{job.cues.length?"Transcribe again (history kept; groups reset)":"Transcribe locally"}</button>}
          </div></details>
          {job.source && <section className="source-player">
            <audio key={job.id} ref={audio} controls preload="metadata" src={`/api/jobs/${job.id}/source`}
              onPlay={()=>audition.stop()}
              onLoadedMetadata={e=>{programmedSeek.current=true;e.currentTarget.currentTime=sampleStartRef.current/1e6;}}
              onSeeked={e=>{
                if(programmedSeek.current){programmedSeek.current=false;return;}
                setSampleStart(Math.round(e.currentTarget.currentTime*1e6));sampleCustomized.current=true;
              }}
              onTimeUpdate={e=>{
                setClock(Math.round(e.currentTarget.currentTime*1e6));
                if(clipEnd.current!==undefined && e.currentTarget.currentTime>=clipEnd.current) {
                  e.currentTarget.pause(); clipEnd.current=undefined;
                }
              }} />
            <div className="live-caption"><small>Original source playback / editable caption text (render cleanup is not applied here)</small><p>{currentCue?.text || "Listen, then refine the transcript."}</p></div>
            <div className="boundary sample-controls">
              <label>Sample start (seconds)<input aria-label="Sample start" type="number" step=".001" min="0"
                max={seconds(job.duration_us)} value={seconds(sampleStart)} onChange={e=>{
                  const us=Math.round(Number(e.target.value)*1e6);setSampleStart(us);sampleCustomized.current=true;
                  if(audio.current && us>=0 && us<job.duration_us){programmedSeek.current=true;audio.current.currentTime=us/1e6;}
                }} /></label>
              <label>Sample length (seconds)<input aria-label="Sample length" type="number" step=".1" min="1" max="30"
                value={sampleLength} onChange={e=>setSampleLength(Number(e.target.value))} /></label>
              <button className="quiet" onClick={()=>seek(sampleStart,Math.min(job.duration_us,sampleStart+sampleLength*1e6))}>Play sample window</button>
              <button disabled={disabled} onClick={()=>void action(()=>render("episode",true))}>Render landscape sample</button>
            </div>
            <p className="muted">{sampleMessage} Sample navigation does not change final ranges or approvals.</p>
          </section>}
          <AudioControls job={job} disabled={disabled} onChange={change} onShowDefault={(mode,revision)=>
            void action(async()=>{
              const saved=await editor.flush();if(!saved)return;
              const updated=await api<Job>(`/jobs/${saved.id}/show-audio`,{method:"PATCH",
                body:JSON.stringify({revision,mode})});
              editor.receive(updated);
              setNotice("Show audio default saved. Existing files are unchanged; render and approve a new version.");
              await refresh();
            })} />
          <div className="tabs" role="tablist">{["studio","clips","review"].map(name=>
            <button role="tab" aria-selected={tab===name} key={name} onClick={()=>setTab(name)}>{name}</button>)}</div>
          <fieldset className={`editor-panels ${tab==="studio"?"studio-editor":""}`}
            disabled={busy || !editable}>
          {tab==="studio" && <section className="panel speaker-panel">
            <h2>Name each voice once</h2>
            <p className="muted">Local diarization groups recurring voices, not real-world identities.
              Listen to samples, name the main speakers once, and correct only questionable groups or turns.
              Ads can contain additional voices; they are not combined into one ad speaker.</p>
            <p className="muted">Four CPU threads. An hour-long repeated-fixture resource check took about
              5 minutes and 742 MiB here, not a podcast accuracy guarantee. Music, overlap and short turns
              can split or confuse groups. Audio and caption timings are unchanged.</p>
            {!status?.speaker_model_ready && <div className="resource">
              <p>Install the public local speaker models once (~47 MB, no account or hosted inference):</p>
              <code>rss2vid-local speaker-model-download --consent</code>
              <p>Then reload this page. No episode is processed until you choose Detect speakers.</p>
              {status?.speaker_model_error && <p className="error">{status.speaker_model_error}</p>}
            </div>}
            <button disabled={disabled || dirty || !job.cues.length || !status?.speaker_model_ready ||
              !!job.speakers?.length} onClick={()=>void action(async()=>{
                await post(`/jobs/${job.id}/speakers/detect`,{revision:job.revision});await refresh();
              })}>{job.speakers?.length ? "Speakers detected" : "Detect speakers locally"}</button>
            {!!job.speakers?.length && <button className="quiet" disabled={disabled || job.speakers.length>=100}
              onClick={()=>{
                const number=Math.max(0,...(job.speakers || []).map(s=>Number(s.label.replace("Speaker ",""))))+1;
                change({speakers:[...(job.speakers || []),{id:newId(),label:`Speaker ${number}`,name:"",confirmed:false}]});
              }}>Add anonymous speaker for a correction</button>}
            <p className="muted">All confirmed photos appear here and in the video automatically.
              Unmatched voices with more than one minute of corrected speech also appear here; shorter voices stay below.
              Type a name after listening; edits save automatically.</p>
            {(()=>{
              const cards=(summary:SpeakerSummary)=>{
              const group=job.speakers?.find(s=>s.id===summary.id) || summary;
              return <article className="speaker-card" key={group.id}>
                <h3>{group.label}{group.name && group.confirmed ? ` / ${group.name}` : ""}</h3>
                <p className="muted">{time(summary.total_us)} detected speaking time / {summary.turn_count} turns</p>
                {summary.total_us<3e6 && <p className="warning">Brief group: listen before assigning an identity.</p>}
                <div className="toolbar">{summary.samples.map((sample,i)=>
                  <button className="quiet" key={sample.turn_id} onClick={()=>{
                    audio.current?.pause();
                    audition.play(job.id,group.id,`${group.id}:${sample.turn_id}`,sample.start_us,sample.end_us);
                  }}>Play {group.label} sample {i+1}{sample.overlap?" (overlap)":""}</button>)}</div>
                <div className="audition-status" role={audition.state?.group===group.id&&audition.state.phase==="error"?"alert":"status"}>
                  {audition.state?.group===group.id && <>
                    {audition.state.phase==="loading"&&audition.state.showLoading?"Preparing local audio...":
                      audition.state.phase==="playing"?"Playing speaker sample":
                      audition.state.phase==="ended"?"Sample finished":
                      audition.state.phase==="error"?audition.state.error:""}
                    {["loading","playing"].includes(audition.state.phase)&&
                      <button className="quiet" onClick={audition.stop}>Stop speaker sample</button>}
                  </>}
                </div>
                {!summary.samples.length && <p className="warning">No turns currently assigned. Merge or reassign below.</p>}
                <label>Name for {group.label}<input value={group.name} maxLength={80}
                  placeholder="Leave unnamed, or enter the name after listening"
                  onChange={e=>{
                    setPortraitRights({...portraitRights,[group.id]:false});
                    change({speakers:job.speakers?.map(s=>s.id===group.id?
                      {...s,name:e.target.value,confirmed:!!e.target.value.trim(),portrait_confirmed:false}:s)});
                  }} /></label>
                <p className="muted">{hasConfirmedPhoto(group)?
                  "This confirmed photo appears automatically in the video. Remove the portrait below for no photo.":
                  "No confirmed photo: this voice has no graphic. Attaching and confirming a photo includes it automatically."}</p>
                <details className="portrait-review"><summary>Local portrait / shared crop</summary>
                  <p className="muted">Name the voice after listening; naming saves automatically. Photos are local, rights-cleared and supplied by you.
                    No confirmed photo: this person has no graphic, not even initials or an empty slot.</p>
                  <label className="check"><input type="checkbox" aria-label={`Portrait rights for ${group.label}`}
                    checked={portraitRights[group.id] || false} onChange={e=>
                      setPortraitRights({...portraitRights,[group.id]:e.target.checked})} />
                    I have image rights and the next photo I choose belongs to {group.name || group.label}.</label>
                  <label>Attach portrait<input type="file" aria-label={`Attach portrait for ${group.label}`}
                    accept="image/png,image/jpeg" disabled={busy || !group.confirmed ||
                      !group.name || !portraitRights[group.id]} onChange={e=>{
                      const file=e.target.files?.[0];if(!file)return;e.currentTarget.value="";
                      void action(async()=>{
                        const saved=await editor.flush();if(!saved)return;
                        const form=new FormData();form.append("file",file);form.append("revision",String(saved.revision));
                        form.append("rights_confirmed","true");form.append("portrait_confirmed","true");
                        await api(`/jobs/${job.id}/speakers/${group.id}/portrait`,{method:"POST",body:form});
                        await refresh();setPortraitRights({...portraitRights,[group.id]:false});
                        setPortraitErrors(previous=>({...previous,[group.id]:""}));
                        setNotice("Local portrait attached. Only visible changes make previous versions stale.");
                      });
                    }} /></label>
                  {group.portrait && <>
                    <img className="portrait-thumb" alt={`Local portrait crop for ${group.label}`}
                      src={`/api/jobs/${job.id}/speakers/${group.id}/portrait?x=${group.crop?.x??.5}&y=${group.crop?.y??.5}&zoom=${group.crop?.zoom??1}`}
                      onLoad={()=>setPortraitErrors(previous=>previous[group.id]?{...previous,[group.id]:""}:previous)}
                      onError={()=>setPortraitErrors(previous=>({...previous,[group.id]:
                        "This photo cannot be read. Attach a replacement above, or use Remove portrait below before rendering."}))} />
                    {portraitErrors[group.id]&&<p className="error" role="alert">{portraitErrors[group.id]}</p>}
                    {!group.portrait_confirmed && <p className="warning">Photo omitted until you reconfirm portrait ownership.</p>}
                    <label className="check"><input type="checkbox" aria-label={`Confirm portrait for ${group.label}`}
                      disabled={!group.confirmed || !group.name} checked={!!group.portrait_confirmed}
                      onChange={e=>change({speakers:job.speakers?.map(s=>s.id===group.id?
                        {...s,portrait_confirmed:e.target.checked}:s)})} />This portrait belongs to the confirmed speaker.</label>
                    {(["x","y","zoom"] as const).map(field=><label key={field}>
                      {field==="zoom"?"Zoom":field==="x"?"Focal point left / right":"Focal point top / bottom"}
                      <input aria-label={`Portrait ${field} for ${group.label}`} type="range"
                        min={field==="zoom"?1:0} max={field==="zoom"?3:1} step=".01"
                        value={group.crop?.[field]??(field==="zoom"?1:.5)}
                        onChange={e=>change({speakers:job.speakers?.map(s=>s.id===group.id?
                          {...s,crop:{x:.5,y:.5,zoom:1,...s.crop,[field]:Number(e.target.value)}}:s)})} /></label>)}
                    <p className="muted">One crop is saved automatically for both formats.</p>
                    <button className="quiet" onClick={()=>change({speakers:job.speakers?.map(s=>s.id===group.id?
                      {...s,person_id:"",portrait:"",portrait_confirmed:false,crop:{x:.5,y:.5,zoom:1}}:s)})}>Remove portrait for {group.label}</button>
                  </>}
                </details>
                <details><summary>Merge a duplicate voice</summary>
                <label>Merge {group.label} into<select aria-label={`Merge ${group.label} into`} value={mergeTargets[group.id] || ""}
                  onChange={e=>setMergeTargets({...mergeTargets,[group.id]:e.target.value})}>
                  <option value="">Choose another group</option>
                  {job.speakers?.filter(s=>s.id!==group.id).map(s=>
                    <option key={s.id} value={s.id}>{s.label}{s.name?` / ${s.name}`:""}</option>)}</select></label>
                <button className="quiet" disabled={disabled || !mergeTargets[group.id]}
                  onClick={()=>void action(async()=>{
                    const target=job.speakers?.find(s=>s.id===mergeTargets[group.id]);
                    if (!target || !window.confirm(`Merge ${group.label} into ${target.label}? The target name stays and all source turns are reassigned.`)) return;
                    const saved=await editor.flush();if(!saved)return;
                    await post(`/jobs/${job.id}/speakers/merge`,{revision:saved.revision,source_id:group.id,target_id:target.id});
                    await refresh();setSpeakerFilter("all");setNotice("Speaker groups merged locally.");
                  })}>Merge {group.label}</button></details>
              </article>;
              };
              const main=(s:SpeakerSummary)=>hasConfirmedPhoto(job.speakers?.find(g=>g.id===s.id)) ||
                s.total_us>60e6 && !job.speakers?.find(g=>g.id===s.id)?.not_main;
              const summaries=job.speaker_summaries || [];
              return <><div className="speaker-grid main-speakers">{summaries.filter(main).map(cards)}</div>
                {!summaries.some(main) && <p>No voices exceed one minute yet. Short voices and corrections remain below.</p>}
                <details onToggle={e=>setOtherVoices(e.currentTarget.open)}>
                  <summary>Other voices and recovery ({summaries.filter(s=>!main(s)).length})</summary>
                  <p className="muted">Short and non-main voices stay separate. Clear Not a main speaker to restore a qualifying voice; this does not automatically add it to the video.</p>
                  {otherVoices && <div className="speaker-grid other-speakers">{summaries.filter(s=>!main(s)).map(cards)}</div>}
                </details></>;
            })()}
            <details onToggle={e=>setCorrections(e.currentTarget.open)}><summary>Correct particular turns or caption attribution</summary>
            {corrections && <>
            {!!job.speaker_turns?.length && <>
              <h3>Correct particular turns</h3><p className="muted">You do not need to label every turn.
                If two voices were combined, add an anonymous speaker and reassign the affected turns.
                Reassignment changes speaker grouping, not source or transcript timings.</p>
              <label>Show speaker turns<select aria-label="Show speaker turns" value={speakerFilter} onChange={e=>{
                setSpeakerFilter(e.target.value);setTurnLimit(50);
              }}><option value="all">All groups</option><option value="unknown">Unknown turns</option>
                <option value="uncertain">Brief / overlapping / Unknown turns</option>
                {job.speakers?.map(s=><option key={s.id} value={s.id}>{s.label}{s.name?` / ${s.name}`:""}</option>)}
              </select></label>
              <div className="cues">{visibleTurns.slice(0,turnLimit).map((turn,i)=>
                <article className="cue" key={turn.id}>
                  <button className="quiet" onClick={()=>seek(turn.start_us,turn.end_us)}>
                    {time(turn.start_us)}-{time(turn.end_us)} Play turn</button>
                  <p>{job.cues.filter(c=>c.start_us<turn.end_us && c.end_us>turn.start_us).map(c=>c.text).join(" ")}</p>
                  {uncertainTurn(turn) && <p className="warning">Brief, overlapping or Unknown turn: listen and correct if needed.</p>}
                  <label>Speaker for turn {i+1}<select aria-label={`Speaker for turn ${i+1}`} disabled={disabled} value={turn.speaker_id}
                    onChange={e=>void action(async()=>{
                      const id=e.target.value,saved=await editor.flush();if(!saved)return;
                      await post(`/jobs/${job.id}/speakers/assign`,{revision:saved.revision,turn_id:turn.id,speaker_id:id});
                      await refresh();setNotice("Turn reassigned locally.");
                    })}><option value="">Unknown</option>{job.speakers?.map(s=>
                      <option key={s.id} value={s.id}>{s.label}{s.name?` / ${s.name}`:""}</option>)}</select></label>
                  {job.speaker_turns?.some(other=>other.id!==turn.id && other.speaker_id!==turn.speaker_id &&
                    other.start_us<turn.end_us && other.end_us>turn.start_us) && <label className="check">
                    <input type="checkbox" aria-label={`Confirm overlap attribution for turn ${i+1}`}
                      disabled={disabled || !turn.speaker_id} checked={!!turn.confirmed}
                      onChange={e=>void action(async()=>{
                        const confirmed=e.target.checked,saved=await editor.flush();if(!saved)return;
                        await post(`/jobs/${job.id}/speakers/assign`,{revision:saved.revision,turn_id:turn.id,
                          speaker_id:turn.speaker_id,confirmed});
                        await refresh();setNotice("Overlap attribution updated.");
                      })} />I can attribute this overlapping turn. Otherwise both named portraits stay unlit.</label>}
                </article>)}</div>
              {visibleTurns.length>turnLimit && <button className="quiet" onClick={()=>setTurnLimit(turnLimit+50)}>Show 50 more turns</button>}
            </>}
            <h3>Caption attribution exceptions</h3>
            <div className="cues">{job.cues.slice(0,turnLimit).map((cue,i)=><article className="cue" key={cue.id}>
              <button className="quiet" onClick={()=>seek(cue.start_us)}>{time(cue.start_us)} Play</button>
              <p>{cue.text}</p>{cue.speaker_warning && <p className="warning">{cue.speaker_warning}</p>}
              {job.speakers?.length ? <label>Speaker for caption {i+1}<select aria-label={`Speaker for caption ${i+1}`} value={cue.speaker_id || ""}
                onChange={e=>updateCue(i,{speaker_id:e.target.value,speaker_override:true,speaker:"",confirmed:false,speaker_warning:""})}>
                <option value="">Unknown</option>{job.speakers?.map(s=><option key={s.id} value={s.id}>{s.name || s.label}</option>)}
              </select></label> : <>
                <label>Existing manual speaker label<input aria-label={`Manual speaker for caption ${i+1}`} value={cue.speaker}
                  onChange={e=>updateCue(i,{speaker:e.target.value,confirmed:false,speaker_id:"",speaker_override:true})} /></label>
                <label className="check"><input type="checkbox" checked={cue.confirmed}
                  onChange={e=>updateCue(i,{confirmed:e.target.checked})} />I listened and confirmed this manual attribution.</label>
              </>}
            </article>)}</div>
            {job.cues.length>turnLimit && <button onClick={()=>setTurnLimit(turnLimit+50)}>Show more caption exceptions</button>}
            </>}</details>
          </section>}
          {tab==="studio" && <section className="panel transcript-editor">
            <div className="section-heading"><h2>Make every caption accurate</h2><span>{job.cues.length} cues / {dirty?"Unsaved changes":"Saved locally"}</span></div>
            <p className="muted">Edit caption text and timings here. All speaker management and exceptional attribution corrections are above.
              Text edits do not invent word alignment.</p>
            {!job.cues.length && <p>Transcribe locally first, or add a manual cue after downloading audio.</p>}
            <button disabled={disabled || !job.source} onClick={()=>{
              const start=job.cues.at(-1)?.end_us || 0;
              change({cues:[...job.cues,{id:newId(),start_us:start,end_us:Math.min(start+3e6,job.duration_us),
                text:"[inaudible]",speaker:"",confirmed:false,warning:""}]});
              setCueLimit(job.cues.length+1);
            }}>Add cue</button>
            <div className="cues">{job.cues.slice(0,cueLimit).map((cue,i)=><article key={cue.id} className={`cue ${cue.id===currentCue?.id?"current":""}`}>
              <div className="cue-controls"><button className="quiet" onClick={()=>seek(cue.start_us)}>{time(cue.start_us)} Play</button>
                <label>Start (s)<input type="number" step=".001" value={seconds(cue.start_us)} onChange={e=>updateCue(i,{start_us:Math.round(Number(e.target.value)*1e6)})} /></label>
                <label>End (s)<input type="number" step=".001" value={seconds(cue.end_us)} onChange={e=>updateCue(i,{end_us:Math.round(Number(e.target.value)*1e6)})} /></label>
              </div>
              <label>Caption {i+1}<textarea value={cue.text} onChange={e=>updateCue(i,{text:e.target.value})} /></label>
              {cue.warning && <p className="warning">{cue.warning}</p>}
              <div className="toolbar">
                <button className="quiet" onClick={()=>{
                  const middle=Math.round((cue.start_us+cue.end_us)/2);
                  const words=cue.text.split(/\s+/), split=Math.max(1,Math.floor(words.length/2));
                  change({cues:job.cues.flatMap((c,j)=>j===i?[
                    {...c,end_us:middle,text:words.slice(0,split).join(" ")},
                    {...c,id:newId(),start_us:middle,text:words.slice(split).join(" ") || "[inaudible]"}]:[c])});
                }}>Split midpoint</button>
                <button className="quiet" disabled={i===job.cues.length-1} onClick={()=>{
                  const next=job.cues[i+1];
                  const sameSpeaker=(cue.speaker_id || next.speaker_id) ? cue.speaker_id===next.speaker_id :
                    cue.speaker===next.speaker && cue.confirmed===next.confirmed;
                  change({cues:job.cues.flatMap((c,j)=>j===i?[{...c,end_us:next.end_us,text:c.text+" "+next.text,
                    ...(!sameSpeaker ? {speaker_id:"",speaker:"",confirmed:false,speaker_override:true,
                      speaker_warning:"Merged captions had different speakers; listen before assigning."} : {})}]:j===i+1?[]:[c])});
                }}>Merge next</button>
                <button className="quiet" onClick={()=>updateCue(i,{text:"[inaudible]"})}>Mark inaudible</button>
                <button className="quiet danger" onClick={()=>change({cues:job.cues.filter((_,j)=>j!==i)})}>Delete cue</button>
              </div>
            </article>)}</div>
            {job.cues.length>cueLimit && <button className="quiet" onClick={()=>setCueLimit(cueLimit+50)}>Show 50 more captions</button>}
          </section>}
          {tab==="clips" && <section className="panel">
            <h2>Find a moment worth sharing</h2><p className="muted">Heuristics measure sentence boundaries and speech coverage, not editorial quality. You decide.</p>
            <div className="toolbar">
              <button disabled={needsSave || disabled || !job.cues.length} onClick={()=>void action(async()=>{
                await post(`/jobs/${job.id}/suggest`,{revision:job.revision});await refresh();
              })}>Suggest clips locally</button>
              <button disabled={!job.source || disabled} onClick={()=>change({clips:[...job.clips,{id:newId(),
                start_us:0,end_us:Math.min(30e6,job.duration_us),title:"New clip",selected:false,rejected:false,
                provenance:"Manual",rationale:""}]})}>Add manual clip</button>
            </div>
            {job.clips.map((clip,i)=><article className="clip" key={clip.id}>
              <div className="eyebrow">{clip.provenance}</div>
              <label>Clip title<input maxLength={120} value={clip.title} onChange={e=>updateClip(i,{title:e.target.value})} /></label>
              <p>{clip.rationale}</p>
              <div className="boundary"><label>Start (seconds)<input type="number" step=".001" value={seconds(clip.start_us)}
                onChange={e=>updateClip(i,{start_us:Math.round(Number(e.target.value)*1e6)})} />
                <input aria-label={`Clip ${i+1} start handle`} type="range" min={0} max={seconds(job.duration_us)} step=".1"
                  value={seconds(clip.start_us)} onChange={e=>updateClip(i,{start_us:Math.round(Number(e.target.value)*1e6)})} /></label>
                <label>End (seconds)<input type="number" step=".001" value={seconds(clip.end_us)}
                  onChange={e=>updateClip(i,{end_us:Math.round(Number(e.target.value)*1e6)})} />
                  <input aria-label={`Clip ${i+1} end handle`} type="range" min={0} max={seconds(job.duration_us)} step=".1"
                    value={seconds(clip.end_us)} onChange={e=>updateClip(i,{end_us:Math.round(Number(e.target.value)*1e6)})} /></label>
              </div>
              <p className="muted">{seconds(clip.end_us-clip.start_us)} seconds / contiguous excerpt / allowed 15-90s</p>
              <p className="excerpt">{job.cues.filter(c=>c.start_us<clip.end_us && c.end_us>clip.start_us).map(c=>c.text).join(" ")}</p>
              <div className="toolbar"><button className="quiet" onClick={()=>seek(clip.start_us,clip.end_us)}>Play interval</button>
                <label className="check"><input type="checkbox" checked={clip.selected} onChange={e=>updateClip(i,{selected:e.target.checked,rejected:false})} />Select for rendering</label>
                <label className="check"><input type="checkbox" checked={clip.rejected} onChange={e=>updateClip(i,{rejected:e.target.checked,selected:false})} />Reject candidate</label>
                <button disabled={disabled || needsSave || !clip.selected} onClick={()=>void action(()=>render(clip.id,true))}>Vertical sample</button>
                <button disabled={disabled || needsSave || !clip.selected} onClick={()=>void action(()=>render(clip.id,false))}>Render vertical</button>
              </div>
            </article>)}
            <details className="manual"><summary>Optional manual Copilot assistance</summary>
              <p className="warning">Copying this excerpt into Copilot sends transcript text to a cloud service and may consume your allowance. This app never sends it automatically.</p>
              <div className="boundary"><label>Excerpt start (s)<input type="number" value={excerptStart} onChange={e=>setExcerptStart(Number(e.target.value))} /></label>
                <label>Excerpt end (s)<input type="number" value={excerptEnd} onChange={e=>setExcerptEnd(Number(e.target.value))} /></label></div>
              <button disabled={needsSave} onClick={()=>void action(async()=>{
                setPromptText((await api<{prompt:string}>(`/jobs/${job.id}/copilot?start_us=${Math.round(excerptStart*1e6)}&end_us=${Math.round(excerptEnd*1e6)}`)).prompt);
              })}>Prepare manual prompt (does not send)</button>
              {promptText && <label>Copy this prompt manually<textarea rows={10} readOnly value={promptText} /></label>}
              <label>Paste returned JSON<textarea rows={6} value={manualText} onChange={e=>setManualText(e.target.value)} /></label>
              <button disabled={needsSave || !manualText} onClick={()=>void action(async()=>{
                await post(`/jobs/${job.id}/import`,{revision:job.revision,text:manualText});await refresh();setManualText("");
              })}>Import as unverified suggestions</button>
            </details>
          </section>}
          {tab==="studio" && <section className="panel brand">
            <h2>A restrained, recognizable identity</h2><p className="muted">Original recording, motion accents, waveform and timed captions. No synthetic hosts or generated imagery.</p>
            <label>Podcast look<select value={job.show_branding || "episode"}
              onChange={event=>change({show_branding:event.target.value as "show"|"episode"})}>
              <option value="show">Remember this look and icon for new podcast episodes</option>
              <option value="episode">Only change this episode</option></select></label>
            <VisualControls job={job} clock={sampleStart} disabled={busy || (!!active && active.kind!=="render")}
              change={change} action={action} flush={editor.flush} />
            <label>Episode title<input value={job.title} maxLength={200} onChange={e=>change({title:e.target.value})} /></label>
            <label>Show name<input value={job.brand.show} maxLength={100} onChange={e=>change({brand:{...job.brand,show:e.target.value}})} /></label>
            {(!job.visual || job.visual.preset==="classic") && <div className="accent-control">
              <label>Accent color<input type="color" value={job.brand.accent}
                onChange={e=>change({brand:{...job.brand,accent:e.target.value}})} /></label>
              <CoverColors key={job.id} jobId={job.id} background="#11141c" accent={job.brand.accent}
                disabled={busy || (!!active && active.kind!=="render")}
                choose={accent=>change({brand:{...job.brand,accent}})} />
            </div>}
            <label>Local logo (PNG/JPEG, up to 10 MiB)<input type="file" accept="image/png,image/jpeg" disabled={busy} onChange={e=>{
              const file=e.target.files?.[0]; if(!file)return;
              void action(async()=>{
                const form=new FormData();form.append("file",file);
                const result=await api<{logo:string}>(`/jobs/${job.id}/logo`,{method:"POST",body:form});
                change({brand:{...job.brand,logo:result.logo},icon_mode:"custom"});
              });
            }} /></label>
            <p>{job.icon_mode==="auto"?"Podcast icon: automatic RSS channel artwork.":
              job.brand.logo?"Custom icon selected; saved automatically.":"No icon; clean typographic layout."}</p>
            {job.icon_notice && <p className="muted">{job.icon_notice}</p>}
            <button className="quiet" onClick={()=>change({brand:{...job.brand,logo:""},icon_mode:"none"})}>Remove logo</button>
            <button disabled={busy} onClick={()=>void action(async()=>{
              const saved=await editor.flush();if(!saved)return;
              editor.receive(await post<Job>(`/jobs/${saved.id}/feed-icon`,{revision:saved.revision}));
            })}>Use RSS icon automatically</button>
          </section>}
          {tab==="review" && <section className="panel">
            <h2>Review what will actually leave the studio</h2><p className="muted">Final encoded files are authoritative. Samples cannot be approved. Changing inputs makes previous versions stale.</p>
            <div className="toolbar"><button disabled={disabled || needsSave || !job.source} onClick={()=>void action(()=>render("episode",true))}>Landscape sample</button>
              <button disabled={disabled || needsSave || !job.source} onClick={()=>void action(()=>render("episode",false))}>Render full landscape</button>
              <button disabled={busy || !job.artifacts?.some(a=>!a.sample&&!a.stale&&a.decision==="approved")}
                onClick={()=>void action(async()=>{
                  await editor.flush();
                  const result=await post<{directory:string,message:string}>(`/jobs/${job.id}/export`);
                  setNotice(`${result.message}. Folder: ${result.directory}`);
                })}>Export approved files locally</button></div>
            {!job.artifacts?.length && <p>No rendered versions yet. Render a sample or final file.</p>}
            <label className="check"><input type="checkbox" checked={showHistory} onChange={e=>setShowHistory(e.target.checked)} />Show stale version history</label>
            <div className="artifacts">{job.artifacts?.filter(a=>showHistory||!a.stale).map(artifact=><ArtifactReview key={artifact.id} artifact={artifact}
              disabled={busy} beforeUpload={editor.flush} decide={(decision,note)=>void action(async()=>{
                await editor.flush();
                await post(`/artifacts/${artifact.id}/decision`,{decision,note});await refresh();
              })} />)}</div>
          </section>}
          </fieldset>
          </details>
        </>}
        <details className="batch-settings"><summary>Batch queue and optional daily publishing</summary><BatchPanel feed={loadedFeedUrl}/></details>
      </main>
    </div>
    <footer>Made locally. Uploads require your explicit authorization. Speaker identities and editorial choices remain yours.</footer>
  </div>;
}

function ArtifactReview({artifact,disabled,decide,beforeUpload}:{artifact:Artifact;disabled:boolean;
  decide:(decision:string,note:string)=>void;beforeUpload:()=>Promise<unknown>}) {
  const [note,setNote]=useState(artifact.note);
  const [guides,setGuides]=useState(false);
  const video=useRef<HTMLVideoElement>(null);
  const vertical=artifact.snapshot.output_id!=="episode";
  return <article className="artifact">
    <div className="section-heading"><h3>{artifact.snapshot.title}</h3>
      <span className="badge">{artifact.stale?"Stale":artifact.sample?"Non-final sample":artifact.decision}</span></div>
    <p className="muted">{vertical?"Vertical 9:16":"Landscape 16:9"} / source {time(artifact.snapshot.start_us)}-{time(artifact.snapshot.end_us)}</p>
    <div className={`video-frame ${vertical?"vertical":""}`}>
      <video ref={video} controls preload="metadata" poster={`/api/artifacts/${artifact.id}/preview.png`}
        src={`/api/artifacts/${artifact.id}/video.mp4`} />
      {guides && <div className={`safe-guide ${vertical?"vertical-guide":""}`} aria-hidden="true" />}
    </div>
    <div className="toolbar">
      <button className="quiet" onClick={()=>{if(video.current)video.current.currentTime=0;}}>Beginning</button>
      <button className="quiet" onClick={()=>{if(video.current)video.current.currentTime=video.current.duration/2;}}>Middle</button>
      <button className="quiet" onClick={()=>{if(video.current)video.current.currentTime=Math.max(0,video.current.duration-5);}}>End</button>
      <label className="check"><input type="checkbox" checked={guides} onChange={e=>setGuides(e.target.checked)} />Safe-area guide</label>
      <a href={`/api/artifacts/${artifact.id}/captions.srt`} target="_blank" rel="noreferrer">Inspect captions</a>
    </div>
    <label>Review note<input value={note} maxLength={500} onChange={e=>setNote(e.target.value)} /></label>
    <div className="toolbar"><button disabled={disabled||artifact.stale||artifact.sample} onClick={()=>decide("approved",note)}>Approve this file</button>
      <button className="quiet danger" disabled={disabled||artifact.stale||artifact.sample} onClick={()=>decide("rejected",note)}>Reject this file</button></div>
    {!artifact.sample && !artifact.stale && artifact.decision==="approved" &&
      <YouTubePanel artifact={artifact} beforeUpload={beforeUpload}/>}
  </article>;
}

createRoot(document.getElementById("root")!).render(<App />);
