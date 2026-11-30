import {useState} from "react";
import {api, Job, post, SpeakerSummary, Status, time} from "./types";
import ScriptEditor from "./ScriptEditor";

type Props={job:Job;status?:Status;busy:boolean;editable:boolean;
  action:(work:()=>Promise<void>)=>Promise<void>;flush:()=>Promise<Job|undefined>;
  receive:(job:Job)=>void;change:(value:Partial<Job>)=>void;
  play:(group:SpeakerSummary)=>void;renderFinal:()=>void;resume:(rights:boolean,models:boolean)=>void};

export default function PreviewFirst({job,status,busy,editable,action,flush,receive,change,play,renderFinal,resume}:Props) {
  const [name,setName]=useState(""),[rights,setRights]=useState(false),[recordingRights,setRecordingRights]=useState(false);
  const [models,setModels]=useState(false);
  const current=job.artifacts?.find(item=>!item.stale && item.snapshot.output_id==="episode");
  const active=job.tasks?.find(task=>["queued","running"].includes(task.status));
  const waiting=!!active || !!job.workflow?.preview_pending;
  const groups=job.speaker_summaries || [];
  const main=groups.filter(group=>group.total_us>60e6 && !job.speakers?.find(person=>person.id===group.id)?.not_main);
  const others=groups.filter(group=>!main.includes(group));
  const people=job.show_profile?.people || [];
  async function assign(group:SpeakerSummary,person_id:string) {
    await action(async()=>{
      const saved=await flush();if(!saved)return;
      receive(await post<Job>(`/jobs/${saved.id}/people/assign`,{revision:saved.revision,speaker_id:group.id,person_id}));
    });
  }
  const card=(summary:SpeakerSummary)=>{
    const group=job.speakers?.find(person=>person.id===summary.id) || summary;
    return <article className="voice-map" key={group.id}>
      <div className="section-heading"><h3>{group.name || group.label}</h3>
        <button className="quiet" disabled={!summary.samples.length} onClick={()=>play(summary)}>Listen to {group.label}</button></div>
      <p className="muted">{time(summary.total_us)} speaking. Match this voice yourself; group numbers never identify a person across episodes.</p>
      {group.portrait_confirmed && group.name && !people.some(person=>person.id===group.person_id) &&
        <button className="quiet" disabled={busy || !editable} onClick={()=>void action(async()=>{
          const saved=await flush();if(!saved)return;
          receive(await post<Job>(`/jobs/${saved.id}/people/remember`,{revision:saved.revision,speaker_id:group.id}));
        })}>Save {group.name}'s confirmed photo for this podcast</button>}
      <div className="person-choices">{people.map(person=><button className={person.id===group.person_id?"chosen":""}
        key={person.id} disabled={busy || !editable} aria-label={`Assign ${person.name} to ${group.label}`}
        onClick={()=>void assign(summary,person.id)}>
        <img alt="" src={`/api/jobs/${job.id}/people/${person.id}/portrait`}/>{person.name}
      </button>)}
        <button className="quiet" disabled={busy || !editable} onClick={()=>void assign(summary,"")}>No photo for {group.label}</button>
      </div>
      <details><summary>Add a person and photo</summary>
        <p className="muted">Saved to this podcast for next time. Choosing a photo confirms the name-to-voice mapping.</p>
        <label>Person name<input aria-label={`Person name for ${group.label}`} value={name} maxLength={80}
          disabled={busy || !editable} onChange={event=>setName(event.target.value)}/></label>
        <label className="check"><input type="checkbox" checked={rights} disabled={busy || !editable}
          onChange={event=>setRights(event.target.checked)}/>I have image rights and this photo belongs to the person I named.</label>
        <label>Choose their photo<input type="file" accept="image/png,image/jpeg"
          disabled={busy || !editable || !name.trim() || !rights} onChange={event=>{
            const file=event.target.files?.[0];event.currentTarget.value="";if(!file)return;
            void action(async()=>{
              const saved=await flush();if(!saved)return;
              const body=new FormData();
              body.append("file",file);body.append("name",name);body.append("rights_confirmed","true");
              body.append("revision",String(saved.revision));body.append("speaker_id",group.id);
              receive(await api<Job>(`/jobs/${saved.id}/people`,{method:"POST",body}));
              setName("");setRights(false);
            });
          }}/></label>
      </details>
    </article>;
  };
  return <>
    <section className="panel primary-preview" aria-label="Video preview">
      <div className="section-heading"><h2>Your video preview</h2>
        <span className="badge">{current?.sample?"Speech-first sample":current?"Full episode":"Preparing locally"}</span></div>
      {job.workflow?.preview_error && <p className="error" role="alert">{job.workflow.preview_error}</p>}
      {current ? <div className="video-frame"><video key={current.id} controls preload="metadata"
        poster={`/api/artifacts/${current.id}/preview.png`} src={`/api/artifacts/${current.id}/video.mp4`}/></div> :
        <div className="preview-placeholder"><p>{waiting?"Preparing your latest speech-first preview.":"Start a preview using your saved podcast look."}</p>
          {!!groups.length && <p>Map voices below now; you do not need to wait for encoding.</p>}</div>}
      <p className="muted">Original voices, timed captions and a waveform. Edits automatically refresh this short encoded preview;
        they never approve or upload a file.</p>
      {!waiting && (!job.workflow?.auto_preview || !current && !job.workflow?.preview_error) && <>
        {!job.show_profile?.rights_confirmed && <label className="check"><input type="checkbox"
          checked={recordingRights} onChange={event=>setRecordingRights(event.target.checked)}/>
          I have permission to adapt this podcast's recordings and artwork.</label>}
        {(!status?.model_ready || !status?.speaker_model_ready) && <label className="check"><input type="checkbox"
          checked={models} onChange={event=>setModels(event.target.checked)}/>
          Allow a one-time public local speech/voice model download if needed (about 550 MB). No audio leaves this computer.</label>}
        <button disabled={busy || !job.show_profile?.rights_confirmed && !recordingRights}
          onClick={()=>resume(recordingRights,models)}>Start automatic preview</button>
      </>}
      {current && <button disabled={busy || !!active} onClick={renderFinal}>Render full video for review</button>}
    </section>
    {!!groups.length && <section className="panel minimal-voices"><h2>Match voices to photos</h2>
      <p className="muted">One click per saved person after listening. Unmapped voices have no photo, initials or empty graphic.
        No-photo is already the default; you can skip this section.</p>
      <div className="speaker-grid">{main.map(card)}</div>
      {!!others.length && <details><summary>Other voices ({others.length})</summary><div className="speaker-grid">{others.map(card)}</div></details>}
      {!!people.length && <details><summary>Manage saved podcast people</summary>
        <p className="muted">Removing a library entry does not remove its photos from existing episodes.</p>
        {people.map(person=><div className="toolbar" key={person.id}><span>{person.name}</span>
          <button className="quiet" disabled={busy} onClick={()=>void action(async()=>{
            const saved=await flush();if(!saved)return;
            receive(await api<Job>(`/jobs/${saved.id}/people/${person.id}`,{method:"DELETE",
              body:JSON.stringify({revision:saved.show_profile!.revision})}));
          })}>Remove saved {person.name}</button></div>)}
      </details>}
    </section>}
    {!!job.cues.length && <ScriptEditor key={job.id} job={job} disabled={busy || !editable} change={change}/>}
  </>;
}
