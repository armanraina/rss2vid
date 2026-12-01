import {useEffect,useState} from "react";
import {api,ShowProfile} from "./types";
import {errorText} from "./libraryTypes";

export default function ShowPeople({feed}:{feed:string}) {
  const [profile,setProfile]=useState<ShowProfile>(),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const [name,setName]=useState(""),[rights,setRights]=useState(false);
  async function load(){setProfile(await api<ShowProfile>(`/library/people?feed=${encodeURIComponent(feed)}`));}
  useEffect(()=>{void load().catch(error=>setError(errorText(error)));},[feed]);
  async function act(work:()=>Promise<void>){setBusy(true);setError("");
    try{await work();}catch(error){setError(errorText(error));}finally{setBusy(false);}}
  return <section className="panel"><h2>People</h2>
    <p className="muted">Reusable, permissioned photos for this podcast. Saving someone here never claims they attended an episode.
      Match a voice in an episode after listening. Every confirmed episode person with a photo gets one tile.</p>
    {error&&<p className="error" role="alert">{error}</p>}
    <div className="people-library">{profile?.people.map(person=><article key={person.id}>
      <img alt={person.name} src={`/api/library/people/${person.id}/portrait?feed=${encodeURIComponent(feed)}`}/>
      <h3>{person.name}</h3>{person.recurring_host&&<span className="badge">Recurring host</span>}
      <button className="quiet" disabled={busy} onClick={()=>void act(async()=>{
        setProfile(await api(`/library/people/${person.id}`,{method:"DELETE",
          body:JSON.stringify({feed,revision:profile.revision})}));
      })}>Remove saved {person.name}</button>
    </article>)}</div>
    {profile&&!profile.people.length&&<p>No saved people yet. Add a person, then match their real voice in an episode.</p>}
    <details><summary>Add a person</summary><fieldset disabled={busy}>
      <label>Name<input value={name} maxLength={80} onChange={event=>setName(event.target.value)}/></label>
      <label className="check"><input type="checkbox" checked={rights} onChange={event=>setRights(event.target.checked)}/>
        I have permission to use this person's photo.</label>
      <label>Portrait<input type="file" accept="image/png,image/jpeg" disabled={!name.trim()||!rights}
        onChange={event=>{const file=event.target.files?.[0];event.target.value="";if(!file)return;
          void act(async()=>{const body=new FormData();body.append("file",file);body.append("feed",feed);
            body.append("name",name.trim());body.append("rights_confirmed","true");
            setProfile(await api("/library/people",{method:"POST",body}));setName("");setRights(false);});}}/></label>
    </fieldset></details>
  </section>;
}
