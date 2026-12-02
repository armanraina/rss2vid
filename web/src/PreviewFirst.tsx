import {useEffect,useState} from "react";
import {api, hasConfirmedPhoto, Job, post, Speaker, SpeakerSummary, Status, time} from "./types";
import ScriptEditor from "./ScriptEditor";
import UnclusteredVoice from "./UnclusteredVoice";
import SavedPersonChoices from "./SavedPersonChoices";
import PhotoSuggestions from "./PhotoSuggestions";

type Props={job:Job;status?:Status;busy:boolean;editable:boolean;outdated:boolean;refreshPreview:()=>void;
  action:(work:()=>Promise<void>)=>Promise<void>;flush:()=>Promise<Job|undefined>;
  receive:(job:Job)=>void;change:(value:Partial<Job>)=>void;
  play:(group:SpeakerSummary)=>void;renderFinal:()=>void;resume:(rights:boolean,models:boolean)=>void;
  playRange:(start:number,end:number)=>void;
  managed?:boolean;hidePlayer?:boolean};

export default function PreviewFirst({job,status,busy,editable,outdated,refreshPreview,action,flush,receive,change,play,playRange,renderFinal,resume,managed=false,hidePlayer=false}:Props) {
  const [names,setNames]=useState<Record<string,string>>({}),[photoRights,setPhotoRights]=useState<Record<string,string>>({});
  const [recordingRights,setRecordingRights]=useState(false);
  const [models,setModels]=useState(false);
  const [playbackError,setPlaybackError]=useState("");
  const [openPeople,setOpenPeople]=useState<string[]>([]);
  const [voicesOpen,setVoicesOpen]=useState(false),[reviewIndex,setReviewIndex]=useState(0);
  const ready=job.speaker_readiness?.ready===true;
  useEffect(()=>{if(ready){setVoicesOpen(false);setOpenPeople([]);setReviewIndex(0);}},[ready]);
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
  for(const summary of [...groups].sort((a,b)=>Number(!!job.speakers?.find(g=>g.id===a.id)?.same_voice_as)-
    Number(!!job.speakers?.find(g=>g.id===b.id)?.same_voice_as))) {
    const group=job.speakers?.find(person=>person.id===summary.id) || summary;
    const same=group.person_id && hasConfirmedPhoto(group) ?
      bundles.find(bundle=>bundle[0].person_id===group.person_id && hasConfirmedPhoto(bundle[0])):
      group.same_voice_as?bundles.find(bundle=>bundle[0].id===group.same_voice_as):undefined;
    const resolved={...summary,...group};
    if(same)same.push(resolved);else bundles.push([resolved]);
  }
  const main=bundles.filter(bundle=>hasConfirmedPhoto(bundle[0]) ||
    bundle.some(group=>job.speaker_readiness?.unresolved.some(item=>item.speaker_id===group.id)) ||
    !bundle[0].not_main && bundle.reduce((sum,g)=>sum+g.total_us,0)>60e6);
  const others=bundles.filter(bundle=>!main.includes(bundle));
  const matched=main.filter(bundle=>hasConfirmedPhoto(bundle[0]));
  const pending=main.filter(bundle=>!hasConfirmedPhoto(bundle[0])).sort((a,b)=>
    Number(b[0].id===job.voice_matching?.likely_guest_id)-Number(a[0].id===job.voice_matching?.likely_guest_id));
  const allPassages=job.speaker_readiness?.unclustered_passages||[];
  const reviewCount=pending.length;
  const currentReview=reviewCount?reviewIndex%reviewCount:0;
  async function assign(group:SpeakerSummary,person_id:string) {
    await action(async()=>{
      const saved=await flush();if(!saved)return;
      receive(await post<Job>(`/jobs/${saved.id}/people/assign`,{revision:saved.revision,speaker_id:group.id,person_id}));
    });
  }
  async function exclude(group:SpeakerSummary) {
    await action(async()=>{
      const saved=await flush();if(!saved)return;
      receive(await post<Job>(`/library/jobs/${saved.id}/speakers/exclude`,
        {revision:saved.revision,speaker_id:group.id}));
    });
  }
  const rememberPerson=(group:Speaker)=>
    group.portrait_confirmed && group.name && !people.some(person=>person.id===group.person_id) &&
      <button className="quiet" disabled={busy || !editable} onClick={()=>void action(async()=>{
        const saved=await flush();if(!saved)return;
        receive(await post<Job>(`/jobs/${saved.id}/people/remember`,{revision:saved.revision,speaker_id:group.id}));
      })}>Save {group.name}'s confirmed photo for this podcast</button>;
  const card=(summary:SpeakerSummary,fragment=false,members=[summary.id])=>{
    const group=job.speakers?.find(person=>person.id===summary.id) || summary;
    const likelyGuest=!fragment&&group.id===job.voice_matching?.likely_guest_id;
    const name=names[group.id]??(likelyGuest?job.guest_name_suggestion||"":"");
    const rights=!!name.trim()&&photoRights[group.id]===name.trim();
    if(group.not_main&&!hasConfirmedPhoto(group))return <article className="voice-map" key={group.id}>
      <h4>Not a main speaker</h4>
      <p className="muted">{job.voice_matching?.defaults?.find(item=>item.speaker_id===group.id)?.reason||
        "Excluded from voice review and speaker graphics."}</p>
      <div className="toolbar"><button className="quiet" disabled={!summary.samples.length} onClick={()=>play(summary)}>Listen</button>
        <button className="quiet" disabled={busy||!editable} onClick={()=>change({speakers:job.speakers?.map(speaker=>
          speaker.id===group.id?{...speaker,not_main:false,same_voice_as:""}:speaker)})}>Review as speaker</button></div>
    </article>;
    return <article className={`voice-map${fragment?" voice-fragment":""}`} key={group.id}>
      <div className="section-heading"><h4>{fragment?group.label:likelyGuest?"Likely guest":"Voice to review"}</h4>
        <button className="quiet" aria-label={`Listen to ${group.label}`} disabled={!summary.samples.length}
          onClick={()=>play(summary)}>Listen</button></div>
      <p className="muted">{time(summary.total_us)} speaking</p>
      {job.voice_matching?.mapped_groups?.filter(item=>item.speaker_id===group.id).map(item=><p className="voice-reuse-reason"
        key={item.speaker_id}>Reused your confirmed host evidence: {item.reason} Change, separate or undo below.</p>)}
      {!fragment&&rememberPerson(group)}
      {!fragment&&job.voice_matching?.suggestions.filter(suggestion=>suggestion.speaker_id===group.id&&
        people.some(person=>person.id===suggestion.person_id&&person.recurring_host)).map(suggestion=>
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
      </select></label>:likelyGuest?<details><summary>Choose an existing person instead</summary>
        <SavedPersonChoices job={job} disabled={busy||!editable}
          label={person=>`Assign ${person.name} to ${group.label}`} onChoose={id=>void assign(summary,id)}/></details>:
        <SavedPersonChoices job={job} disabled={busy||!editable}
          label={person=>`Assign ${person.name} to ${group.label}`} onChoose={id=>void assign(summary,id)}/>}
      {job.voice_undo?.includes(group.id) && <button className="quiet" disabled={busy || !editable}
        onClick={()=>void action(async()=>{
          const saved=await flush();if(!saved)return;
          receive(await post<Job>(`/jobs/${saved.id}/people/undo`,{revision:saved.revision,speaker_id:group.id}));
        })}>Undo last assignment for {group.label}</button>}
      <button className="quiet" disabled={busy||!editable||!!group.not_main&&!hasConfirmedPhoto(group)}
        onClick={()=>void exclude(summary)}>
        {fragment?"Exclude this fragment":hasConfirmedPhoto(group)?"Remove photo / not a main speaker":
          "Ad, clip or other audio"}</button>
      {group.same_voice_as&&<button className="quiet" disabled={busy||!editable}
        onClick={()=>change({speakers:job.speakers?.map(speaker=>speaker.id===group.id?
          {...speaker,same_voice_as:""}:speaker)})}>Review separately</button>}
      {!fragment&&<details open={likelyGuest||undefined}><summary>{likelyGuest?"Name and photo":"Add a person and photo"}</summary>
        {members.length>1&&<p className="muted">This names all {members.length} acoustically grouped fragments. Edit them separately below if needed.</p>}
        <label>Person name<input aria-label={`Person name for ${group.label}`} value={name} maxLength={80}
          disabled={busy || !editable} onChange={event=>{
            setNames({...names,[group.id]:event.target.value});
            setPhotoRights({...photoRights,[group.id]:""});
          }}/></label>
        <label className="check"><input type="checkbox" checked={rights} disabled={busy || !editable}
          onChange={event=>setPhotoRights({...photoRights,[group.id]:event.target.checked?name.trim():""})}/>I have image rights and this photo belongs to the person I named.</label>
        <PhotoSuggestions jobId={job.id} speakerId={group.id} name={name} rights={rights}
          disabled={busy||!editable} choose={candidate=>action(async()=>{
            const saved=await flush();if(!saved)return;
            receive(await post<Job>(`/jobs/${saved.id}/photos/select`,{revision:saved.revision,
              speaker_id:group.id,name,candidate_id:candidate,rights_confirmed:rights}));
            setNames(previous=>({...previous,[group.id]:""}));
            setPhotoRights(previous=>({...previous,[group.id]:""}));
          })}/>
        <label>Choose their photo<input type="file" accept="image/png,image/jpeg"
          disabled={busy || !editable || !name.trim() || !rights} onChange={event=>{
            const file=event.target.files?.[0];event.currentTarget.value="";if(!file)return;
            void action(async()=>{
              const saved=await flush();if(!saved)return;
              const body=new FormData();
              body.append("file",file);body.append("name",name);body.append("rights_confirmed","true");
              body.append("revision",String(saved.revision));body.append("speaker_id",group.id);
              receive(await api<Job>(`/jobs/${saved.id}/people`,{method:"POST",body}));
              setNames(previous=>({...previous,[group.id]:""}));
              setPhotoRights(previous=>({...previous,[group.id]:""}));
            });
          }}/></label>
      </details>}
    </article>;
  };
  const personCard=(bundle:SpeakerSummary[])=>{
    const group=bundle[0],person=people.find(person=>person.id===group.person_id);
    if(!hasConfirmedPhoto(group))return <section className="person-group" key={group.id}
      aria-label={`Unmatched ${group.label}`}>{card({...group,total_us:bundle.reduce((sum,item)=>sum+item.total_us,0)},false,bundle.map(item=>item.id))}
      {bundle.length>1&&<details><summary>Grouped fragments ({bundle.length})</summary>
        {bundle.map(summary=>card(summary,true))}</details>}</section>;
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
        <span className="badge">{current?.sample?"Speech-first sample":current?"Full episode":waiting?"Preparing locally":"No current preview"}</span></div>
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
          {!!groups.length&&!ready && <p>Map voices below now; you do not need to wait for encoding.</p>}</div>}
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
    {(!!groups.length||job.speaker_readiness?.ready===false)&&<section id="episode-voice-review" tabIndex={-1}
      className={`panel minimal-voices${ready?" is-resolved":""}${voicesOpen?" is-editing":""}`} aria-label="Episode voice review">
      {ready?<div className="matched-summary" role="status"><h2>Speakers matched</h2><div className="matched-avatars">
        {matched.map(bundle=><img key={bundle[0].person_id||bundle[0].id} alt={bundle[0].name}
          src={bundle[0].person_id?`/api/jobs/${job.id}/people/${bundle[0].person_id}/portrait`:
            `/api/jobs/${job.id}/speakers/${bundle[0].id}/portrait`}/>)}</div>
        <button className="quiet" aria-expanded={voicesOpen} onClick={()=>setVoicesOpen(!voicesOpen)}>
          {voicesOpen?"Done editing speakers":"Edit speakers"}</button></div>:<h2>Review voices</h2>}
      {(!ready||voicesOpen)&&<>
        {!ready&&reviewCount>0&&<div className="voice-review-progress"><div><p className="muted">
          {reviewCount} review {reviewCount===1?"item":"items"} remaining. Several items can belong to the same person.</p>
          </div>
          {reviewCount>1&&<button className="quiet" onClick={()=>setReviewIndex(currentReview+1)}>Skip for now</button>}</div>}
        {!ready&&currentReview<pending.length&&personCard(pending[currentReview])}
        {!ready&&!reviewCount&&<p role="status">{active?.kind==="voice-match"?
          "Grouping brief speaker changes…":"Voice grouping is not complete. Check automatic recognition in People, or use timing corrections below."}</p>}
        {!!matched.length&&<div className="speaker-grid matched-people">{matched.map(personCard)}</div>}
        {!!others.length&&<details><summary>Other audio and brief fragments ({others.length})</summary><div className="speaker-grid">{others.map(personCard)}</div></details>}
        {!!allPassages.length&&<details><summary>Speaker timing corrections</summary>
          <UnclusteredVoice job={job} passage={allPassages[0]} busy={busy} editable={editable}
            action={action} flush={flush} receive={receive} playRange={playRange}/>
        </details>}
        {!!job.voice_passages?.items.length&&<details><summary>Automatic voice decisions</summary>
          {job.voice_passages.items.map(item=><div className="toolbar" key={item.id}>
            <span>{time(item.start_us)}–{time(item.end_us)} · {item.reason}</span>
            <button className="quiet" onClick={()=>playRange(item.start_us,item.end_us)}>Listen</button>
            {item.kind!=="review"&&<button className="quiet" disabled={busy||!editable} onClick={()=>void action(async()=>{
              const saved=await flush();if(!saved)return;
              receive(await post<Job>(`/library/jobs/${job.id}/voice-decisions/review`,
                {revision:saved.revision,decision_id:item.id}));
            })}>Review this decision</button>}
          </div>)}
        </details>}
        {!!job.unclustered_decisions?.length&&<details><summary>Passage decisions</summary>
          {job.unclustered_decisions.filter(item=>job.speakers?.some(group=>group.id===item.speaker_id)).map(item=>
            <div className="toolbar" key={item.speaker_id}><span>{time(item.start_us)}–{time(item.end_us)}</span>
              <button className="quiet" disabled={busy||!editable} onClick={()=>void action(async()=>{
                const saved=await flush();if(!saved)return;
                receive(await post<Job>(`/library/jobs/${job.id}/unclustered/undo`,
                  {revision:saved.revision,speaker_id:item.speaker_id}));
              })}>Undo this passage decision</button></div>)}
        </details>}
      </>}
    </section>}
    {!!job.cues.length && <ScriptEditor key={job.id} job={job} disabled={busy || !editable} change={change}/>}
  </>;
}
