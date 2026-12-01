import {useEffect,useState} from "react";
import {api,Job,post,ShowProfile,time} from "./types";
import SavedPersonChoices from "./SavedPersonChoices";

export default function UnclusteredVoice({job,passage,busy,editable,action,flush,receive,playRange}:{
  job:Job;passage:{start_us:number;end_us:number};busy:boolean;editable:boolean;
  action:(work:()=>Promise<void>)=>Promise<void>;flush:()=>Promise<Job|undefined>;receive:(job:Job)=>void;
  playRange:(start:number,end:number)=>void;
}){
  const [addedPerson,setAddedPerson]=useState("");
  const [name,setName]=useState(""),[rights,setRights]=useState(false);
  useEffect(()=>setAddedPerson(""),[passage.start_us,passage.end_us]);
  function decide(person_id:string){
    void action(async()=>{
      const saved=await flush();if(!saved)return;
      receive(await post<Job>(`/library/jobs/${job.id}/unclustered`,
        {revision:saved.revision,...passage,...(person_id?{person_id}:{not_main:true})}));
    });
  }
  return <article className="unclustered-review" aria-label="Unassigned speech passage">
    <h3>Unassigned passage · {time(passage.start_us)}–{time(passage.end_us)}</h3>
    <p>Listen, then decide for this passage only. Other passages may be different people.</p>
    <button className="quiet" disabled={busy||!job.source}
      onClick={()=>playRange(passage.start_us-500_000,passage.end_us+500_000)}>Listen to this passage</button>
    <SavedPersonChoices job={job} disabled={busy||!editable} onChoose={decide} includePersonId={addedPerson}
      label={person=>`Match this passage to ${person.name}`}/>
    <div className="toolbar">
      <button className="quiet" disabled={busy||!editable} onClick={()=>decide("")}>Not a main speaker for this passage</button>
    </div>
    <details><summary>Add a person and photo</summary>
      <label>Person name<input value={name} maxLength={80} disabled={busy||!editable}
        onChange={event=>setName(event.target.value)}/></label>
      <label className="check"><input type="checkbox" checked={rights} disabled={busy||!editable}
        onChange={event=>setRights(event.target.checked)}/>I have image rights and this photo belongs to the person I named.</label>
      <label>Choose their photo<input type="file" accept="image/png,image/jpeg" disabled={busy||!editable||!rights||!name.trim()}
        onChange={event=>{
          const file=event.target.files?.[0];event.currentTarget.value="";if(!file)return;
          void action(async()=>{
            const body=new FormData();body.append("file",file);body.append("feed",job.episode.feed);
            body.append("name",name);body.append("rights_confirmed","true");
            const profile=await api<ShowProfile>("/library/people",{method:"POST",body});
            const created=profile.people.find(person=>!job.show_profile?.people.some(previous=>previous.id===person.id));
            if(!created)throw new Error("The new person was not returned. Reload this episode before matching.");
            receive(await api<Job>(`/jobs/${job.id}?editor=true`));setAddedPerson(created.id);setName("");setRights(false);
          });
        }}/></label>
    </details>
  </article>;
}
