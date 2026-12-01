import {useEffect,useState} from "react";
import {api, hasConfirmedPhoto, Job, post, Speaker, SpeakerSummary, Status, time} from "./types";
import ScriptEditor from "./ScriptEditor";
import VoiceMemory from "./VoiceMemory";

type Props={job:Job;status?:Status;busy:boolean;editable:boolean;outdated:boolean;refreshPreview:()=>void;
  action:(work:()=>Promise<void>)=>Promise<void>;flush:()=>Promise<Job|undefined>;
  receive:(job:Job)=>void;change:(value:Partial<Job>)=>void;
  play:(group:SpeakerSummary)=>void;renderFinal:()=>void;resume:(rights:boolean,models:boolean)=>void;
  managed?:boolean;hidePlayer?:boolean};

export default function PreviewFirst({job,status,busy,editable,outdated,refreshPreview,action,flush,receive,change,play,renderFinal,resume,managed=false,hidePlayer=false}:Props) {
  const [name,setName]=useState(""),[rights,setRights]=useState(false),[recordingRights,setRecordingRights]=useState(false);
  const [models,setModels]=useState(false);
  const [voiceConsent,setVoiceConsent]=useState<Record<string,boolean>>({});
  const [playbackError,setPlaybackError]=useState("");
  const [openPeople,setOpenPeople]=useState<string[]>([]);
  const current=outdated?undefined:job.artifacts?.find(item=>!item.stale && item.snapshot.output_id==="episode" &&
    (!item.sample || item.key===job.preview_key));
  useEffect(()=>setPlaybackError(""),[current?.id]);
  const active=job.tasks?.find(task=>["queued","running"].includes(task.status));
  const waiting=outdated || !!active || !!job.workflow?.preview_pending;
  const lastRender=job.tasks?.find(task=>task.kind==="render");
  const previewError=job.workflow?.preview_error || (!waiting && !current && lastRender?.status==="failed"?
    lastRender.message:"");
  const groups=job.speaker_summaries || [];
  const people=[...(job.show_profile?.people || [])].sort((a,b)=>Number(!!b.recurring_host)-Number(!!a.recurring_host));
  const bundles:SpeakerSummary[][]=[];
  for(const summary of groups) {
    const group=job.speakers?.find(person=>person.id===summary.id) || summary;
    const same=group.person_id && hasConfirmedPhoto(group) ?
      bundles.find(bundle=>bundle[0].person_id===group.person_id && hasConfirmedPhoto(bundle[0])):undefined;
    const resolved={...summary,...group};
    if(same)same.push(resolved);else bundles.push([resolved]);
  }
  const main=bundles.filter(bundle=>hasConfirmedPhoto(bundle[0]) ||
    bundle.some(group=>job.speaker_readiness?.unresolved.some(item=>item.speaker_id===group.id)) ||
    !bundle[0].not_main && bundle.reduce((sum,g)=>sum+g.total_us,0)>60e6);
  const others=bundles.filter(bundle=>!main.includes(bundle));
  async function assign(group:SpeakerSummary,person_id:string) {
    await action(async()=>{
      const saved=await flush();if(!saved)return;
      receive(await post<Job>(`/jobs/${saved.id}/people/assign`,{revision:saved.revision,speaker_id:group.id,person_id}));
    });
  }
  const rememberPerson=(group:Speaker)=>
    group.portrait_confirmed && group.name && !people.some(person=>person.id===group.person_id) &&
      <button className="quiet" disabled={busy || !editable} onClick={()=>void action(async()=>{
        const saved=await flush();if(!saved)return;
        receive(await post<Job>(`/jobs/${saved.id}/people/remember`,{revision:saved.revision,speaker_id:group.id}));
      })}>Save {group.name}'s confirmed photo for this podcast</button>;
  const card=(summary:SpeakerSummary,fragment=false)=>{
    const group=job.speakers?.find(person=>person.id===summary.id) || summary;
    return <article className={`voice-map${fragment?" voice-fragment":""}`} key={group.id}>
      <div className="section-heading"><h4>{group.label}</h4>
        <button className="quiet" disabled={!summary.samples.length} onClick={()=>play(summary)}>Listen to {group.label}</button></div>
      <p className="muted">{time(summary.total_us)} speaking</p>
      {job.voice_matching?.mapped_groups?.filter(item=>item.speaker_id===group.id).map(item=><p className="voice-reuse-reason"
        key={item.speaker_id}>Reused your confirmed host evidence: {item.reason} Change, separate or undo below.</p>)}
      {!fragment&&rememberPerson(group)}
      {!fragment&&job.voice_matching?.suggestions.filter(suggestion=>suggestion.speaker_id===group.id).map(suggestion=>
        <div className="voice-suggestion" key={suggestion.person_id}><p>Local audio suggestion: {suggestion.name}
          {suggestion.recurring_host?" (recurring host)":""}. Similarity {suggestion.similarity}; not a confirmed identity.</p>
          <button disabled={busy || !editable} onClick={()=>void assign(summary,suggestion.person_id)}>
            Confirm suggested {suggestion.name} for {group.label}</button></div>)}
      {group.person_id ? <label>Change or separate {group.label}<select
        aria-label={`Person for ${group.label}`} value={group.person_id} disabled={busy || !editable}
        onChange={event=>void assign(summary,event.target.value)}>
        {!people.some(person=>person.id===group.person_id) && <option value={group.person_id}>{group.name}</option>}
        <option value="">Separate / no photo (keep caption name)</option>
        {people.map(person=><option key={person.id} value={person.id}>{person.name}
          {groups.some(other=>other.id!==group.id && other.person_id===person.id)?" (group with existing voice)":""}</option>)}
      </select></label>:<div className="person-choices">{people.map(person=><button className={person.id===group.person_id?"chosen":""}
        key={person.id} disabled={busy || !editable} aria-label={`Assign ${person.name} to ${group.label}`}
        onClick={()=>void assign(summary,person.id)}>
        <img alt="" src={`/api/jobs/${job.id}/people/${person.id}/portrait`}/>
        {groups.some(other=>other.id!==group.id && other.person_id===person.id)?"Group with ":""}{person.name}
      </button>)}
        <button className="quiet" disabled={busy || !editable} onClick={()=>void assign(summary,"")}>No photo for {group.label}</button>
      </div>}
      {job.voice_undo?.includes(group.id) && <button className="quiet" disabled={busy || !editable}
        onClick={()=>void action(async()=>{
          const saved=await flush();if(!saved)return;
          receive(await post<Job>(`/jobs/${saved.id}/people/undo`,{revision:saved.revision,speaker_id:group.id}));
        })}>Undo last assignment for {group.label}</button>}
      <button className="quiet" disabled={busy||!editable||!!group.not_main&&!hasConfirmedPhoto(group)}
        onClick={()=>change({speakers:job.speakers?.map(speaker=>speaker.id===group.id?
          {...speaker,portrait:"",portrait_confirmed:false,person_id:"",not_main:true}:speaker)})}>
        {fragment?"Exclude this fragment":hasConfirmedPhoto(group)?"Remove photo / not a main speaker":
          group.not_main?"Not a main speaker":"Mark not a main speaker"}</button>
      {group.person_id&&hasConfirmedPhoto(group)&&job.voice_matching?.enabled&&<details>
        <summary>Remember this voice locally</summary>
        <label className="check"><input type="checkbox" checked={!!voiceConsent[group.id]} disabled={busy||!editable}
          onChange={event=>setVoiceConsent({...voiceConsent,[group.id]:event.target.checked})}/>I permit a local voice fingerprint from this confirmed fragment.</label>
        <button className="quiet" disabled={busy||!editable||!voiceConsent[group.id]} onClick={()=>void action(async()=>{
          const saved=await flush();if(!saved)return;
          receive(await post<Job>(`/jobs/${saved.id}/voices/analyze`,
            {revision:saved.revision,speaker_id:group.id,consent:true}));setVoiceConsent({...voiceConsent,[group.id]:false});
        })}>Remember {group.name}'s confirmed voice locally</button>
      </details>}
      {!fragment&&<details><summary>Add a person and photo</summary>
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
      </details>}
    </article>;
  };
  const personCard=(bundle:SpeakerSummary[])=>{
    const group=bundle[0],person=people.find(person=>person.id===group.person_id);
    if(!hasConfirmedPhoto(group))return <section className="person-group" key={group.id}
      aria-label={`Unmatched ${group.label}`}>{bundle.map(summary=>card(summary))}</section>;
    const identity=group.person_id||group.id,open=openPeople.includes(identity);
    const fragmentIds=new Set(bundle.map(fragment=>fragment.id));
    return <details className="matched-person" key={identity} open={open} aria-label={`Matched person ${group.name}`}
      onToggle={event=>{
        const expanded=event.currentTarget.open;
        setOpenPeople(previous=>previous.includes(identity)===expanded?previous:
          expanded?[...previous,identity]:previous.filter(value=>value!==identity));
      }}>
      <summary aria-label={`Edit ${group.name}`}>
        <img className="person-avatar" alt="" src={person?`/api/jobs/${job.id}/people/${person.id}/portrait`:
          `/api/jobs/${job.id}/speakers/${group.id}/portrait`}/>
        <span className="matched-person-name">{group.name}</span><span className="matched-person-edit">Edit</span>
      </summary>
      {open&&<div className="matched-person-details">
        <p className="muted">Corrections apply to the chosen fragment only. Excluding one does not remove this person
          from other fragments or from People.</p>
        {bundle.map(summary=>card(summary,true))}
        <div className="person-tools">
          {rememberPerson(group)}
          <details><summary>Portrait crop</summary>
            {(["x","y","zoom"] as const).map(axis=><label key={axis}>{axis==="x"?"Horizontal position":axis==="y"?"Vertical position":"Zoom"}
              <input type="range" min={axis==="zoom"?1:0} max={axis==="zoom"?3:1} step=".01"
                value={group.crop?.[axis]??(axis==="zoom"?1:.5)} disabled={busy||!editable}
                onChange={event=>{
                  const value=Number(event.target.value);
                  change({speakers:job.speakers?.map(speaker=>fragmentIds.has(speaker.id)?
                    {...speaker,crop:{x:.5,y:.5,zoom:1,...group.crop,[axis]:value}}:speaker)});
                }}/></label>)}
          </details>
        </div>
      </div>}
    </details>;
  };
  return <>
    {!hidePlayer&&<section className="panel primary-preview" aria-label="Video preview">
      <div className="section-heading"><h2>Your video preview</h2>
        <span className="badge">{current?.sample?"Speech-first sample":current?"Full episode":"Preparing locally"}</span></div>
      {previewError && <p className="error" role="alert">{previewError}</p>}
      {playbackError&&<p className="error" role="alert">{playbackError}</p>}
      {job.icon_notice && <p className="muted">{job.icon_notice}</p>}
      {current ? <div className="video-frame"><video key={current.id} controls preload="metadata"
        poster={`/api/artifacts/${current.id}/preview.png`} src={`/api/artifacts/${current.id}/video.mp4`}
        onError={()=>setPlaybackError("This encoded file could not be played. Check the launcher and preserved version history; an unplayable file is not a successful preview.")}/></div> :
        <div className="preview-placeholder"><p>{outdated?"Saving your latest edits before refreshing the preview.":
          waiting?"Preparing your latest speech-first preview.":previewError?"The latest preview could not be rendered.":
          "A current preview is not ready yet."}</p>
          {!!job.artifacts?.some(item=>item.snapshot.output_id==="episode") &&
            <p>The previous video is out of date and is not shown as your current preview.</p>}
          {!!groups.length && <p>Map voices below now; you do not need to wait for encoding.</p>}</div>}
      <p className="muted">Original voices, timed captions and a waveform. Edits automatically refresh this short encoded preview;
        they never approve or upload a file.</p>
      {!waiting && !current && job.workflow?.auto_preview &&
        <button disabled={busy} onClick={refreshPreview}>{previewError?"Retry short preview":"Refresh short preview"}</button>}
      {!managed && !waiting && !job.workflow?.auto_preview && <>
        {!job.show_profile?.rights_confirmed && <label className="check"><input type="checkbox"
          checked={recordingRights} onChange={event=>setRecordingRights(event.target.checked)}/>
          I have permission to adapt this podcast's recordings and artwork.</label>}
        {(!status?.model_ready || !status?.speaker_model_ready) && <label className="check"><input type="checkbox"
          checked={models} onChange={event=>setModels(event.target.checked)}/>
          Allow a one-time public local speech/voice model download if needed (about 550 MB). No audio leaves this computer.</label>}
        <button disabled={busy || !job.show_profile?.rights_confirmed && !recordingRights}
          onClick={()=>resume(recordingRights,models)}>Start automatic preview</button>
      </>}
      {!managed && current && <button disabled={busy || !!active} onClick={renderFinal}>Render full video for review</button>}
    </section>}
    {!!groups.length && <section className="panel minimal-voices"><h2>Voices and photos</h2>
      <p className="muted">{job.speaker_readiness?.ready?"Confirmed people appear in the video automatically.":
        "Listen and match the voices that need attention, or mark them not a main speaker."}</p>
      <div className="speaker-grid">{main.map(personCard)}</div>
      {!!others.length && <details><summary>Other voices ({others.length})</summary><div className="speaker-grid">{others.map(personCard)}</div></details>}
      <VoiceMemory key={job.id} job={job} busy={busy} action={action} flush={flush} receive={receive} referencesOnly/>
    </section>}
    {!!job.cues.length && <ScriptEditor key={job.id} job={job} disabled={busy || !editable} change={change}/>}
  </>;
}
