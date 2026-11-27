import React, {useEffect, useRef, useState} from "react";
import {createRoot} from "react-dom/client";
import {api, post, time, seconds, newId, Job, Feed, Episode, Status, Cue, Clip, Artifact} from "./types";
import "./style.css";

function App() {
  const [ready, setReady] = useState(false);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [job, setJob] = useState<Job>();
  const [status, setStatus] = useState<Status>();
  const [feed, setFeed] = useState<Feed>();
  const [url, setUrl] = useState("https://www.spreaker.com/show/5817649/episodes/feed");
  const [rights, setRights] = useState(false);
  const [language, setLanguage] = useState("en");
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [tab, setTab] = useState("transcript");
  const [showHistory, setShowHistory] = useState(false);
  const [clock, setClock] = useState(0);
  const [excerptStart, setExcerptStart] = useState(0);
  const [excerptEnd, setExcerptEnd] = useState(60);
  const [manualText, setManualText] = useState("");
  const [promptText, setPromptText] = useState("");
  const audio = useRef<HTMLAudioElement>(null);
  const clipEnd = useRef<number | undefined>(undefined);
  const selectedJob = useRef<string | undefined>(undefined);
  const dirtyRef = useRef(false);
  dirtyRef.current = dirty;

  async function action(run: () => Promise<void>) {
    setError(""); setBusy(true);
    try { await run(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    finally { setBusy(false); }
  }

  async function refresh(id = selectedJob.current) {
    setJobs(await api<Job[]>("/jobs"));
    if (id && !dirtyRef.current) {
      const current = await api<Job>(`/jobs/${id}`);
      if (selectedJob.current === id && !dirtyRef.current) {
        setJob(previous => !dirtyRef.current && (!previous || previous.id !== current.id ||
          current.revision >= previous.revision) ? current : previous);
      }
    }
  }

  useEffect(() => {
    const initialize = () => void action(async () => {
      const token = new URLSearchParams(location.hash.slice(1)).get("session");
      if (token) {
        await api("/session", {method:"POST", headers:{"X-Session":token}, body:"{}"});
        history.replaceState(null, "", location.pathname + location.search);
      }
      setStatus(await api<Status>("/status"));
      setJobs(await api<Job[]>("/jobs"));
      setReady(true);
    });
    initialize();
    window.addEventListener("hashchange", initialize);
    return () => window.removeEventListener("hashchange", initialize);
  }, []);

  useEffect(() => {
    if (!ready) return;
    const timer = setInterval(() => {
      void refresh().catch(e => setError(String(e)));
    }, 2000);
    return () => clearInterval(timer);
  }, [ready]);

  function change(update: Partial<Job>) {
    if (job) { dirtyRef.current=true; setJob({...job, ...update}); setDirty(true); setNotice(""); }
  }

  async function open(id: string) {
    if (dirty) { setError("Save or reload your edits before switching episodes."); return; }
    selectedJob.current = id;
    setJob(await api<Job>(`/jobs/${id}`));
    setTab("transcript"); setClock(0); clipEnd.current = undefined;
  }

  async function save() {
    if (!job) return;
    setSaving(true);
    try {
      await api(`/jobs/${job.id}`, {method:"PATCH", body:JSON.stringify({
        revision:job.revision, title:job.title, language:job.language,
        cues:job.cues, clips:job.clips, brand:job.brand,
      })});
      dirtyRef.current = false; setDirty(false);
      await refresh(); setNotice("Edits saved locally.");
    } finally { setSaving(false); }
  }

  function seek(us: number, end?: number) {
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

  async function selectEpisode(episode: Episode, enclosure: string) {
    const created = await post<Job>("/jobs", {episode:{...episode,url:enclosure}, rights_confirmed:rights, language});
    await refresh(); await open(created.id);
  }

  async function render(output: string, sample: boolean) {
    if (!job || dirty) { setError("Save edits before rendering."); return; }
    await post(`/jobs/${job.id}/render`, {output_id:output, sample, revision:job.revision});
    await refresh();
  }

  const active = job?.tasks?.find(t => ["queued","running"].includes(t.status));
  const disabled = busy || saving || !!active;
  const needsSave = busy || dirty;
  const currentCue = job?.cues.find(c => c.start_us <= clock && c.end_us > clock);

  return <div className="studio">
    <header className="topbar">
      <div className="wordmark">rss<span>2</span>vid <small>LOCAL REVIEW STUDIO</small></div>
      <div className="privacy"><span className="dot" /> Original audio. Human decisions. No uploads.</div>
    </header>
    <div className="banner" aria-live="polite">
      {error && <div role="alert" className="error">{error}</div>}
      {notice && <div className="success">{notice}</div>}
      {!ready && !error && <p>Connecting to your private local session...</p>}
    </div>
    {ready && <div className="shell">
      <aside className="sidebar">
        <h2>Episode library</h2><p className="muted">One recording, thoughtfully reviewed.</p>
        <div className="resource">{status?.free_gib} GiB free
          <br />{status?.model_ready ? "Local speech model ready" : "Speech model not installed"}
          {status?.error && <p className="error">{status.error}</p>}
          {!status?.model_ready && <p>Run <code>rss2vid-local model-download --consent</code> once, then refresh.</p>}
        </div>
        <label>RSS feed<input value={url} onChange={e=>setUrl(e.target.value)} type="url" /></label>
        <button disabled={busy} onClick={()=>void action(async()=>setFeed(await post<Feed>("/feed",{url})))}>
          Load episode list
        </button>
        <label>Recording language<input value={language} maxLength={3} onChange={e=>setLanguage(e.target.value)} /></label>
        <label className="check"><input type="checkbox" checked={rights} onChange={e=>setRights(e.target.checked)} />
          I have permission to adapt this recording and artwork.</label>
        {feed && <div className="feed"><h3>{feed.show}</h3><p className="muted">{feed.episodes.length} episodes; no automatic downloads.</p>
          {feed.episodes.map((episode,i)=><details key={i}><summary>{episode.title}</summary>
            <p>{episode.date}</p><p>{episode.description}</p>
            {episode.enclosures.length === 0 && <p>No supported audio enclosure.</p>}
            {episode.enclosures.map((enclosure,j)=><div key={j}>
              <small>{new URL(enclosure.url, location.origin).hostname} / {enclosure.type} / {enclosure.length || "unknown"} bytes</small>
              <button disabled={!rights || busy || dirty} onClick={()=>void action(()=>selectEpisode(episode,enclosure.url))}>Choose this episode</button>
            </div>)}
          </details>)}
        </div>}
        <h3>Your projects</h3>
        <nav className="projects">{jobs.map(j=><button key={j.id} className={j.id===job?.id?"chosen":""}
          disabled={busy || dirty} onClick={()=>void action(()=>open(j.id))}>
          {j.title}<small>{j.stage} / {time(j.duration_us)}</small>
        </button>)}</nav>
      </aside>
      <main>
        {!job ? <section className="empty">
          <div className="eyebrow">RECORDING TO REVIEW</div><h1>Your voice.<br />A polished video.<br />Your final say.</h1>
          <p>Choose an RSS episode to create a landscape video and selected vertical clips.
            Transcription and rendering stay on this computer.</p>
          <div className="steps"><span>01 Choose</span><span>02 Refine</span><span>03 Render</span><span>04 Review</span></div>
        </section> : <>
          <section className="episode-header"><div className="eyebrow">{job.stage} / {time(job.duration_us)} / revision {job.revision}</div>
            <h1>{job.title}</h1><div className="toolbar">
              {!job.source && <button disabled={disabled} onClick={()=>void action(async()=>{
                await post(`/jobs/${job.id}/prepare/download`); await refresh();
              })}>Download selected audio</button>}
              {job.source && <button disabled={disabled || !status?.model_ready || dirty} onClick={()=>void action(async()=>{
                await post(`/jobs/${job.id}/prepare/transcribe`); await refresh();
              })}>{job.cues.length ? "Transcribe again (preserves edit history)" : "Transcribe locally"}</button>}
              <button disabled={!dirty || busy || saving} onClick={()=>void action(save)}>{saving?"Saving...":dirty?"Save edits":"Saved"}</button>
              <button className="quiet" disabled={busy} onClick={()=>void action(async()=>{
                dirtyRef.current=false; setDirty(false); await refresh(); setNotice("Reloaded saved version.");
              })}>Reload saved version</button>
            </div>
          </section>
          {job.tasks?.slice(0,3).map(task=><div key={task.id} className="task">
            <div><strong>{task.kind}</strong> / {task.status}<span>{task.message}</span></div>
            {["queued","running"].includes(task.status) ? <>
              <progress max={1} value={task.progress} />
              <button className="quiet" disabled={busy} onClick={()=>void action(async()=>{await post(`/jobs/${job.id}/cancel`);await refresh();})}>Cancel</button>
            </> : ["failed","interrupted","cancelled"].includes(task.status) &&
              <button disabled={disabled || dirty} onClick={()=>void action(async()=>{await post(`/jobs/${job.id}/retry/${task.id}`);await refresh();})}>Retry stage</button>}
          </div>)}
          {job.source && <section className="source-player">
            <audio key={job.id} ref={audio} controls preload="metadata" src={`/api/jobs/${job.id}/source`}
              onTimeUpdate={e=>{
                setClock(Math.round(e.currentTarget.currentTime*1e6));
                if(clipEnd.current!==undefined && e.currentTarget.currentTime>=clipEnd.current) {
                  e.currentTarget.pause(); clipEnd.current=undefined;
                }
              }} />
            <div className="live-caption"><small>Source playback / editable caption text</small><p>{currentCue?.speaker && <strong>{currentCue.speaker}: </strong>}{currentCue?.text || "Listen, then refine the transcript."}</p></div>
          </section>}
          <div className="tabs" role="tablist">{["transcript","clips","brand","review"].map(name=>
            <button role="tab" aria-selected={tab===name} key={name} onClick={()=>setTab(name)}>{name}</button>)}</div>
          {tab==="transcript" && <section className="panel">
            <div className="section-heading"><h2>Make every caption accurate</h2><span>{job.cues.length} cues / {dirty?"Unsaved changes":"Saved locally"}</span></div>
            <p className="muted">Names require listening and explicit confirmation. Unknown remains unnamed. Text edits do not invent word alignment.</p>
            {!job.cues.length && <p>Transcribe locally first, or add a manual cue after downloading audio.</p>}
            <button disabled={disabled || !job.source} onClick={()=>{
              const start=job.cues.at(-1)?.end_us || 0;
              change({cues:[...job.cues,{id:newId(),start_us:start,end_us:Math.min(start+3e6,job.duration_us),
                text:"[inaudible]",speaker:"",confirmed:false,warning:""}]});
            }}>Add cue</button>
            <div className="cues">{job.cues.map((cue,i)=><article key={cue.id} className={`cue ${cue.id===currentCue?.id?"current":""}`}>
              <div className="cue-controls"><button className="quiet" onClick={()=>seek(cue.start_us)}>{time(cue.start_us)} Play</button>
                <label>Start (s)<input type="number" step=".001" value={seconds(cue.start_us)} onChange={e=>updateCue(i,{start_us:Math.round(Number(e.target.value)*1e6)})} /></label>
                <label>End (s)<input type="number" step=".001" value={seconds(cue.end_us)} onChange={e=>updateCue(i,{end_us:Math.round(Number(e.target.value)*1e6)})} /></label>
              </div>
              <label>Caption {i+1}<textarea value={cue.text} onChange={e=>updateCue(i,{text:e.target.value})} /></label>
              {cue.warning && <p className="warning">{cue.warning}</p>}
              <div className="cue-actions"><label>Speaker label<input placeholder="Unknown / Speaker 1 / confirmed name" value={cue.speaker}
                onChange={e=>updateCue(i,{speaker:e.target.value,confirmed:false})} /></label>
                <label className="check"><input type="checkbox" checked={cue.confirmed} onChange={e=>updateCue(i,{confirmed:e.target.checked})} />I listened and confirmed this name</label>
              </div>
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
                  change({cues:job.cues.flatMap((c,j)=>j===i?[{...c,end_us:next.end_us,text:c.text+" "+next.text}]:j===i+1?[]:[c])});
                }}>Merge next</button>
                <button className="quiet" onClick={()=>updateCue(i,{text:"[inaudible]"})}>Mark inaudible</button>
                <button className="quiet danger" onClick={()=>change({cues:job.cues.filter((_,j)=>j!==i)})}>Delete cue</button>
              </div>
            </article>)}</div>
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
          {tab==="brand" && <section className="panel brand">
            <h2>A restrained, recognizable identity</h2><p className="muted">Original recording, motion accents, waveform and timed captions. No synthetic hosts or generated imagery.</p>
            <label>Episode title<input value={job.title} maxLength={200} onChange={e=>change({title:e.target.value})} /></label>
            <label>Show name<input value={job.brand.show} maxLength={100} onChange={e=>change({brand:{...job.brand,show:e.target.value}})} /></label>
            <label>Accent color<input type="color" value={job.brand.accent} onChange={e=>change({brand:{...job.brand,accent:e.target.value}})} /></label>
            <label>Local logo (PNG/JPEG, up to 10 MiB)<input type="file" accept="image/png,image/jpeg" disabled={busy} onChange={e=>{
              const file=e.target.files?.[0]; if(!file)return;
              void action(async()=>{
                const form=new FormData();form.append("file",file);
                const result=await api<{logo:string}>(`/jobs/${job.id}/logo`,{method:"POST",body:form});
                change({brand:{...job.brand,logo:result.logo}});
              });
            }} /></label>
            <p>{job.brand.logo?"Logo selected; save to apply.":"No logo; clean typographic layout."}</p>
            <button className="quiet" onClick={()=>change({brand:{...job.brand,logo:""}})}>Remove logo</button>
            {feed?.artwork && <button disabled={busy} onClick={()=>void action(async()=>{
              const result=await post<{logo:string}>(`/jobs/${job.id}/artwork`,{url:feed.artwork});
              change({brand:{...job.brand,logo:result.logo}});
            })}>Use selected feed artwork (permission required)</button>}
          </section>}
          {tab==="review" && <section className="panel">
            <h2>Review what will actually leave the studio</h2><p className="muted">Final encoded files are authoritative. Samples cannot be approved. Changing inputs makes previous versions stale.</p>
            <div className="toolbar"><button disabled={disabled || needsSave || !job.source} onClick={()=>void action(()=>render("episode",true))}>Landscape sample</button>
              <button disabled={disabled || needsSave || !job.source} onClick={()=>void action(()=>render("episode",false))}>Render full landscape</button>
              <button disabled={busy || dirty || !job.artifacts?.some(a=>!a.sample&&!a.stale&&a.decision==="approved")}
                onClick={()=>void action(async()=>{
                  const result=await post<{directory:string,message:string}>(`/jobs/${job.id}/export`);
                  setNotice(`${result.message}. Folder: ${result.directory}`);
                })}>Export approved files locally</button></div>
            {!job.artifacts?.length && <p>No rendered versions yet. Render a sample or final file.</p>}
            <label className="check"><input type="checkbox" checked={showHistory} onChange={e=>setShowHistory(e.target.checked)} />Show stale version history</label>
            <div className="artifacts">{job.artifacts?.filter(a=>showHistory||!a.stale).map(artifact=><ArtifactReview key={artifact.id} artifact={artifact}
              disabled={busy || dirty} decide={(decision,note)=>void action(async()=>{
                await post(`/artifacts/${artifact.id}/decision`,{decision,note});await refresh();
              })} />)}</div>
          </section>}
        </>}
      </main>
    </div>}
    <footer>Made locally. Nothing is uploaded. Speaker identities and editorial choices remain yours.</footer>
  </div>;
}

function ArtifactReview({artifact,disabled,decide}:{artifact:Artifact;disabled:boolean;decide:(decision:string,note:string)=>void}) {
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
  </article>;
}

createRoot(document.getElementById("root")!).render(<App />);
