import {useEffect,useState} from "react";
import {CameraPositionState,Job,post} from "./types";
import {errorText} from "./libraryTypes";
import "./CameraPositions.css";

type Props={job:Job;disabled:boolean;beforeSave?:()=>Promise<unknown>;onChange?:()=>Promise<void>};
export default function CameraPositions({job,disabled,beforeSave,onChange}:Props){
  const state=job.camera_positions;
  const [draft,setDraft]=useState<CameraPositionState|undefined>(state);
  const [selected,setSelected]=useState(""),[dirty,setDirty]=useState(false);
  const [busy,setBusy]=useState(false),[error,setError]=useState("");
  function reset(value=state){
    setDraft(value?{...value,tracks:value.tracks?.map(t=>({...t,rect:[...t.rect]})),
      assignments:{...value.suggestions,...value.assignments}}:undefined);
    setDirty(false);setSelected("");setError("");
  }
  useEffect(()=>{
    if(!dirty||draft?.source_key!==state?.source_key)reset();
  },[state?.source_key,state?.revision,job.id]);
  if(!state||state.state==="unavailable")return null;
  const analysis=job.tasks?.find(t=>t.kind==="camera-positions");
  const task=analysis&&["queued","running"].includes(analysis.status)?analysis:undefined;
  const failed=analysis&&["failed","interrupted","cancelled"].includes(analysis.status)?analysis:undefined;
  const stale=draft?.revision!==state.revision||draft?.source_key!==state.source_key;
  const path=`/library/jobs/${job.id}/camera/positions`;
  async function act(work:()=>Promise<void>){
    setBusy(true);setError("");
    try{await beforeSave?.();await work();await onChange?.();}
    catch(error){setError(errorText(error));}finally{setBusy(false);}
  }
  const tracks=draft?.tracks||[];
  const current=tracks.find(t=>t.id===selected);
  function assign(person:string){
    if(!draft||!selected)return;
    const assignments={...draft.assignments};
    delete assignments[selected];
    if(person)assignments[selected]=person;
    setDraft({...draft,assignments});setDirty(true);
  }
  return <section className="camera-positions" aria-label="Camera names">
    <h3>Who is where</h3>
    <p className="muted">{state.origin==="automatic"?"Placed from short speaking samples. Click a box to correct.":
      "Click a box and choose a person. Seating is remembered for this podcast."}</p>
    {!!Object.keys(state.people||{}).length?<fieldset disabled={disabled||busy||!!task}>
      {draft?.frame&&<div className="camera-position-frame" onClick={event=>{
        if(disabled||busy||task)return;
        const box=event.currentTarget.getBoundingClientRect();
        const x=(event.clientX-box.left)/box.width,y=(event.clientY-box.top)/box.height;
        if(selected){
          setDraft({...draft,tracks:tracks.map(t=>t.id===selected?{...t,rect:[
            Math.max(0,Math.min(1-t.rect[2],x-t.rect[2]/2)),
            Math.max(0,Math.min(1-t.rect[3],y-t.rect[3]/2)),t.rect[2],t.rect[3]]}:t)});
          setDirty(true);
        }
      }}>
        <img alt="Camera seating sample" src={`/api${path}/frame?revision=${state.revision}`} draggable={false}/>
        {tracks.map((track,index)=><button key={track.id} className="camera-position-box" type="button"
          aria-label={`Choose person for position ${index+1}`} aria-pressed={selected===track.id}
          style={{left:`${track.rect[0]*100}%`,top:`${track.rect[1]*100}%`,
            width:`${track.rect[2]*100}%`,height:`${track.rect[3]*100}%`}}
          onClick={event=>{event.stopPropagation();setSelected(track.id);}}>
          <span>{draft.assignments?.[track.id]?state.people?.[draft.assignments[track.id]]:index+1}</span>
        </button>)}
      </div>}
      {current&&<div className="toolbar"><label>Person at position {tracks.indexOf(current)+1}
        <select value={draft?.assignments?.[selected]||""} onChange={event=>assign(event.target.value)}>
          <option value="">Not assigned / off screen</option>
          {Object.entries(state.people||{}).map(([id,name])=><option key={id} value={id}
            disabled={Object.entries(draft?.assignments||{}).some(([track,person])=>person===id&&track!==selected)}>{name}</option>)}
        </select></label>
        <button className="quiet" type="button" onClick={()=>{
          if(!draft)return;const assignments={...draft.assignments};delete assignments[selected];
          setDraft({...draft,tracks:tracks.filter(t=>t.id!==selected),assignments});setSelected("");setDirty(true);
        }}>Remove box</button></div>}
      {current&&<p className="muted">Click the picture to move this box to the person’s head.</p>}
      {current&&<details><summary>Adjust box size</summary>{[2,3].map((axis,index)=><label key={axis}>
        {index===0?"Box width (%)":"Box height (%)"}<input type="number" min="2" max="60" step="1"
          value={Math.round(current.rect[axis]*100)} onChange={event=>{
            const value=Number(event.target.value)/100;
            if(!draft||!Number.isFinite(value)||value<.02||value>.6)return;
            setDraft({...draft,tracks:tracks.map(t=>{
              if(t.id!==selected)return t;const rect=[...t.rect];rect[axis]=value;
              rect[index]=Math.min(rect[index],1-value);return {...t,rect};
            })});setDirty(true);
          }}/></label>)}</details>}
      {draft?.frame&&tracks.length<8&&<button className="quiet" type="button" onClick={()=>{
        if(!draft)return;const id=`manual-${Date.now()}`;
        setDraft({...draft,tracks:[...tracks,{id,rect:[.435,.32,.13,.2]}]});setSelected(id);setDirty(true);
      }}>Add missed person</button>}
      {draft?.frame&&<button type="button" disabled={stale||
        !Object.keys(draft?.assignments||{}).length&&!["manual","automatic"].includes(state.origin||"")}
        onClick={()=>void act(async()=>{
          const value=await post<CameraPositionState>(path,{revision:draft!.revision,source_key:draft!.source_key,
            assignments:draft!.assignments,tracks:tracks.map(t=>({id:t.id,rect:t.rect}))});
          reset(value);
        })}>{state.origin==="manual"?"Save camera names":"Confirm who is where"}</button>}
      <button className="quiet" type="button" onClick={()=>void act(async()=>{
        await post(`${path}/analyze`,{revision:state.revision,source_key:state.source_key});
      })}>{draft?.frame?"Find positions again":"Find people"}</button>
    </fieldset>:<p className="muted">Confirm voices first to place their names.</p>}
    {task&&<p role="status">{task.message||"Finding positions in short local samples…"}</p>}
    {!task&&failed&&<p role="alert" className="warning">{failed.message} Use Find positions again to retry.</p>}
    {stale&&dirty&&<p className="warning">Positions changed while you were editing.{" "}
      <button className="quiet" type="button" onClick={()=>reset()}>Reload positions</button></p>}
    {error&&<p role="alert" className="error">{error}</p>}
    {state.tracking_pending&&<p role="status">Tracking the adjusted placement in short samples.</p>}
    <small>Names fade in on first speech and after 3 quiet minutes. Uncertain positions use the corner.</small>
  </section>;
}
