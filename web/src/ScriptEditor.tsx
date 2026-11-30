import {useState} from "react";
import {Cue, Job} from "./types";

export default function ScriptEditor({job,disabled,change}:{job:Job;disabled:boolean;change:(value:Partial<Job>)=>void}) {
  const [open,setOpen]=useState(false),[limit,setLimit]=useState(100);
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
      {groups.map((group,index)=><section key={index}><h3>{group.name}</h3>
        {group.paragraphs.map(({cue,index})=><textarea key={cue.id} aria-label={`Script paragraph ${index+1}`}
          value={cue.text} rows={Math.max(2,Math.ceil(cue.text.length/85))}
          onChange={event=>change({cues:job.cues.map((paragraph,i)=>i===index?{...paragraph,text:event.target.value}:paragraph)})}/>)}
      </section>)}
      {job.cues.length>limit && <button className="quiet" onClick={()=>setLimit(limit+100)}>Show more script</button>}
    </fieldset>}
  </details>;
}
