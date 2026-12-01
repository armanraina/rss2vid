import {useState} from "react";
import {Job,Person} from "./types";

export default function SavedPersonChoices({job,disabled,onChoose,label,includePersonId=""}:{
  job:Job;disabled:boolean;onChoose:(id:string)=>void;label:(person:Person)=>string;includePersonId?:string;
}){
  const [query,setQuery]=useState("");
  const people=job.show_profile?.people.filter(person=>person.rights_confirmed)||[];
  const quick=people.filter(person=>person.recurring_host||person.id===includePersonId||
    job.speakers?.some(group=>group.person_id===person.id&&group.confirmed&&group.portrait_confirmed));
  const results=query.trim()?people.filter(person=>person.name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase())):[];
  const choice=(person:Person)=><button key={person.id} disabled={disabled} aria-label={label(person)}
    onClick={()=>onChoose(person.id)}><img alt="" src={`/api/jobs/${job.id}/people/${person.id}/portrait`}/>{person.name}</button>;
  return <>
    {!!quick.length&&<div className="person-choices" aria-label="Hosts and confirmed episode people">{quick.map(choice)}</div>}
    <details className="saved-person-search"><summary>Find a returning guest</summary>
      <label>Search saved people<input value={query} disabled={disabled} onChange={event=>setQuery(event.target.value)}/></label>
      {query.trim()?results.length?<div className="person-choices">{results.map(choice)}</div>:<p className="muted">No saved person matches.</p>:
        <p className="muted">Type a name to find someone from an earlier episode.</p>}
    </details>
  </>;
}
