import {useState} from "react";
import {api,Job,newId,post,seconds,time} from "./types";

export default function SpeakerCorrections({job,disabled,change,flush,receive,action}:{
  job:Job;disabled:boolean;change:(value:Partial<Job>)=>void;flush:()=>Promise<Job|undefined>;
  receive:(job:Job)=>void;action:(work:()=>Promise<void>)=>Promise<void>;
}) {
  const [open,setOpen]=useState(false),[source,setSource]=useState(""),[target,setTarget]=useState("");
  const [limit,setLimit]=useState(40),[timings,setTimings]=useState(false);
  const speakers=job.speakers||[];
  async function mutate(path:string,values:Record<string,unknown>) {
    const saved=await flush();if(!saved)return;
    await post(`/jobs/${job.id}/speakers/${path}`,{revision:saved.revision,...values});
    receive(await api<Job>(`/jobs/${job.id}?editor=true`));
  }
  return <details onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>Precise timing and voice correction</summary>
    {open&&<fieldset disabled={disabled}>
      <p className="muted">Optional technical corrections. Names and photos stay explicit; text editing belongs in Edit script.</p>
      <div className="toolbar">
        <label>Duplicate voice<select value={source} onChange={event=>setSource(event.target.value)}>
          <option value="">Choose voice</option>{speakers.map(speaker=><option key={speaker.id} value={speaker.id}>
            {speaker.name||speaker.label}</option>)}</select></label>
        <label>Merge into<select value={target} onChange={event=>setTarget(event.target.value)}>
          <option value="">Choose destination</option>{speakers.filter(speaker=>speaker.id!==source).map(speaker=>
            <option key={speaker.id} value={speaker.id}>{speaker.name||speaker.label}</option>)}</select></label>
        <button className="quiet" disabled={!source||!target||source===target}
          onClick={()=>void action(async()=>{
            await mutate("merge",{source_id:source,target_id:target});setSource("");setTarget("");
          })}>Merge duplicate voice</button>
        {!speakers.length&&job.source&&job.cues.length>0&&<button className="quiet"
          onClick={()=>void action(()=>mutate("detect",{}))}>Detect missing voices locally</button>}
        <button className="quiet" onClick={()=>change({speakers:[...speakers,{id:newId(),
          label:`Speaker ${speakers.length+1}`,name:"",confirmed:false}]})}>Add anonymous voice group</button>
      </div>
      {(job.speaker_turns||[]).slice(0,limit).map(turn=><label key={turn.id}>
        Voice at {time(turn.start_us)}–{time(turn.end_us)}
        <select value={turn.speaker_id} onChange={event=>void action(()=>mutate("assign",{
          turn_id:turn.id,speaker_id:event.target.value,confirmed:true}))}>
          <option value="">Unassigned voice</option>{speakers.map(speaker=><option key={speaker.id} value={speaker.id}>
            {speaker.name||speaker.label}</option>)}</select>
      </label>)}
      {(job.speaker_turns?.length||0)>limit&&<button className="quiet" onClick={()=>setLimit(limit+40)}>Show more voice turns</button>}
      <label className="check"><input type="checkbox" checked={timings}
        onChange={event=>setTimings(event.target.checked)}/>Show caption timing controls</label>
      {timings&&job.cues.slice(0,limit).map(cue=><div className="setting-row" key={cue.id}>
        <span>{cue.text.slice(0,100)}</span>
        <label>Start seconds<input type="number" step=".001" min="0" defaultValue={seconds(cue.start_us)}
          key={`${cue.id}-start-${cue.start_us}`} onBlur={event=>{
            if(event.target.value==="")return;
            const start_us=Math.round(Number(event.target.value)*1e6);
            if(Number.isFinite(start_us)&&start_us!==cue.start_us)
              change({cues:job.cues.map(item=>item.id===cue.id?{...item,start_us}:item)});
          }}/></label>
        <label>End seconds<input type="number" step=".001" min="0" defaultValue={seconds(cue.end_us)}
          key={`${cue.id}-end-${cue.end_us}`} onBlur={event=>{
            if(event.target.value==="")return;
            const end_us=Math.round(Number(event.target.value)*1e6);
            if(Number.isFinite(end_us)&&end_us!==cue.end_us)
              change({cues:job.cues.map(item=>item.id===cue.id?{...item,end_us}:item)});
          }}/></label>
      </div>)}
      {timings&&job.cues.length>limit&&<button className="quiet" onClick={()=>setLimit(limit+40)}>Show more caption timings</button>}
    </fieldset>}
  </details>;
}
