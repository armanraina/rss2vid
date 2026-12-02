import {useState} from "react";
import {Cue, Job} from "./types";

export default function ScriptEditor({job,disabled,change}:{job:Job;disabled:boolean;change:(value:Partial<Job>)=>void}) {
  const [open,setOpen]=useState(false),[limit,setLimit]=useState(100);
  const corrections=job.transcript_corrections||[];
  const groups:{name:string;paragraphs:{cue:Cue;index:number}[]}[]=[];
  job.cues.slice(0,limit).forEach((cue,index)=>{
    const speaker=job.speakers?.find(person=>person.id===cue.speaker_id);
    const name=speaker?.name || speaker?.label || cue.speaker || "Unassigned voice";
    if(groups.at(-1)?.name!==name)groups.push({name,paragraphs:[]});
    groups.at(-1)!.paragraphs.push({cue,index});
  });
  return <details className="panel script-document" onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>Edit script</summary>
    {open && <fieldset disabled={disabled}>
      <p className="muted">Optional corrections, grouped by voice. Changes save automatically; caption timing stays unchanged.</p>
      {corrections.length>0 && <details><summary>Spelling changes ({corrections.length})</summary>
        {corrections.map(record=><p key={record.id}>
          <span>{record.edits.map(edit=>`${edit.before} → ${edit.after}`).join("; ")}</span>{" "}
          <button className="quiet" disabled={record.status!=="applied" ||
            job.cues.find(cue=>cue.id===record.cue_id)?.text!==record.after}
            onClick={()=>change({cues:job.cues.map(cue=>cue.id===record.cue_id?{...cue,text:record.before}:cue)})}>
            Undo spelling change
          </button>{record.status!=="applied" && <span className="muted"> {record.status==="reverted"?"Undone":"Edited by you"}</span>}
        </p>)}
      </details>}
      {job.transcript_refresh?.proofreading?.message && job.transcript_refresh.proofreading.status!=="off" &&
        <p className="muted">{job.transcript_refresh.proofreading.message}</p>}
      {groups.map((group,index)=><section key={index}><h3>{group.name}</h3>
        {group.paragraphs.map(({cue,index})=><textarea key={cue.id} aria-label={`Script paragraph ${index+1}`}
          value={cue.text} rows={Math.max(2,Math.ceil(cue.text.length/85))}
          onChange={event=>change({cues:job.cues.map((paragraph,i)=>i===index?{...paragraph,text:event.target.value}:paragraph)})}/>)}
      </section>)}
      {job.cues.length>limit && <button className="quiet" onClick={()=>setLimit(limit+100)}>Show more script</button>}
    </fieldset>}
  </details>;
}
