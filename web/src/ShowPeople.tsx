import {useEffect,useState} from "react";
import {api,Job,post,ShowProfile} from "./types";
import {errorText,LibraryEpisode} from "./libraryTypes";
import {HostSetup,canLearn,hostStatus,recognitionOn} from "./hostRecognition";
import "./ShowPeople.css";

export default function ShowPeople({feed,rows}:{feed:string;rows:LibraryEpisode[]}) {
  const [profile,setProfile]=useState<ShowProfile>(),[setup,setSetup]=useState<HostSetup>();
  const [error,setError]=useState(""),[busy,setBusy]=useState(false),[editing,setEditing]=useState("");
  const [adding,setAdding]=useState(false),[name,setName]=useState(""),[rights,setRights]=useState(false);
  const [episode,setEpisode]=useState(""),[comparison,setComparison]=useState<Job>();
  async function load(){
    const [people,hosts]=await Promise.all([api<ShowProfile>(`/library/people?feed=${encodeURIComponent(feed)}`),
      api<HostSetup>(`/shows/hosts/setup?feed=${encodeURIComponent(feed)}`)]);
    setProfile(people);setSetup(hosts);
  }
  useEffect(()=>{void load().catch(error=>setError(errorText(error)));},[feed]);
  useEffect(()=>{
    if(busy||!setup||!recognitionOn(setup)||!setup.hosts.some(host=>
      host.status==="initializing"||host.initialization?.status==="running"))return;
    const timer=setTimeout(()=>void load().catch(error=>setError(errorText(error))),2500);
    return()=>clearTimeout(timer);
  },[setup,busy]);
  useEffect(()=>{
    setComparison(undefined);if(!episode)return;
    let active=true,timer:ReturnType<typeof setTimeout>;
    async function read(){try{const current=await api<Job>(`/jobs/${episode}?editor=true`);
      if(active){setComparison(current);timer=setTimeout(read,2500);}
    }catch(error){if(active)setError(errorText(error));}}
    void read();return()=>{active=false;clearTimeout(timer);};
  },[episode]);
  async function act(work:()=>Promise<void>){setBusy(true);setError("");
    try{await work();await load();}catch(error){setError(errorText(error));}finally{setBusy(false);}}
  async function recognize(enabled:boolean,restore_hosts:string[]=[]){
    if(!setup)return;
    await post("/shows/hosts/recognition",{feed,revision:setup.revision,enabled,restore_hosts});
  }
  const people=profile?.people||[],hosts=people.filter(person=>person.recurring_host);
  const guests=people.filter(person=>!person.recurring_host),compare=comparison?.voice_matching?.comparison;
  const canCompare=!!setup&&recognitionOn(setup)&&!!compare&&compare.eligible_groups>0&&
    ["eligible","setup_required"].includes(compare.status)&&
    !setup.hosts.some(host=>host.status==="initializing")&&
    setup.hosts.some(host=>host.usable_reference_count>0||canLearn(host));
  const personCard=(person:ShowProfile["people"][number])=>{
    const host=setup?.hosts.find(host=>host.person_id===person.id);
    return <article className={`show-person${host?"":" is-guest"}`} key={person.id}>
      <img alt={person.name} src={`/api/library/people/${person.id}/portrait?feed=${encodeURIComponent(feed)}`}/>
      <h3>{person.name}</h3>
      {host&&setup&&<p role="status">{hostStatus(host,setup)}</p>}
      <button className="quiet" disabled={busy} aria-expanded={editing===person.id}
        aria-label={`Edit ${person.name}`} onClick={()=>setEditing(editing===person.id?"":person.id)}>Edit</button>
      {editing===person.id&&<div>
        <label className="check"><input type="checkbox" checked={!!person.recurring_host} disabled={busy}
          onChange={event=>void act(async()=>{
            if(!profile)return;
            await post("/shows/hosts",{feed,revision:profile.revision,
              auto_reuse_hosts_enabled:!!profile.auto_reuse_hosts_enabled,
              recurring_hosts:profile.people.filter(item=>item.id===person.id?event.target.checked:item.recurring_host).map(item=>item.id)});
          })}/>Recurring host</label>
        {host&&<details><summary>Voice details</summary>
          <p>{host.initialization?.reason||host.reason}</p>
          {setup&&recognitionOn(setup)&&<button className="quiet" disabled={busy||host.status==="initializing"}
            onClick={()=>void act(()=>recognize(true,[person.id]))}>Try known speech for {person.name}</button>}
          {host.references?.map(reference=><div key={reference.id}>
            <p>{reference.title} · {Math.round(reference.seconds)}s · {reference.usable?"Current":reference.reason}</p>
            <button className="quiet" disabled={busy} onClick={()=>void act(async()=>{
              await api(`/shows/hosts/references/${reference.id}`,{method:"DELETE",body:JSON.stringify({feed,revision:setup!.revision})});
            })}>Forget this voice example</button>
          </div>)}
        </details>}
        <button className="quiet" disabled={busy} onClick={()=>void act(async()=>{
          await api(`/library/people/${person.id}`,{method:"DELETE",body:JSON.stringify({feed,revision:profile!.revision})});
          setEditing("");
        })}>Delete {person.name}</button>
      </div>}
    </article>;
  };
  return <section className="panel show-people"><div className="section-heading"><h2>People</h2>
    <button className="quiet" disabled={busy} aria-expanded={adding} onClick={()=>setAdding(!adding)}>Add person</button></div>
    {error&&<p className="error" role="alert">{error}</p>}
    {setup&&<><label className="check"><input type="checkbox" checked={recognitionOn(setup)} disabled={busy}
      onChange={event=>void act(()=>recognize(event.target.checked))}/>Recognize hosts automatically</label>
      <p className="muted">Allow short local voice fingerprints from already human-identified host speech to recognize them across this podcast; no full-history audio scan or upload.</p></>}
    <h3>Hosts</h3>
    {hosts.length?<div className="show-people-list">{hosts.map(personCard)}</div>:
      <p className="muted">No hosts selected. Add a person, then set their role in Edit.</p>}
    {!!guests.length&&<details><summary>Guests ({guests.length})</summary><div className="show-people-list">{guests.map(personCard)}</div></details>}
    {adding&&<fieldset disabled={busy}><legend>Add a person</legend>
      <label>Name<input autoFocus value={name} maxLength={80} onChange={event=>setName(event.target.value)}/></label>
      <label className="check"><input type="checkbox" checked={rights} onChange={event=>setRights(event.target.checked)}/>
        I have permission to use this person's photo.</label>
      <label>Portrait<input type="file" accept="image/png,image/jpeg" disabled={!name.trim()||!rights}
        onChange={event=>{const file=event.target.files?.[0];event.target.value="";if(!file)return;
          void act(async()=>{const body=new FormData();body.append("file",file);body.append("feed",feed);
            body.append("name",name.trim());body.append("rights_confirmed","true");
            await api("/library/people",{method:"POST",body});setName("");setRights(false);setAdding(false);});}}/></label>
    </fieldset>}
    <details><summary>Advanced</summary>
      {setup&&!recognitionOn(setup)&&(setup.enabled||setup.auto_reuse_hosts_enabled||setup.host_fingerprint_consent)&&
        <p>Earlier, narrower voice permissions remain unchanged until you explicitly enable recognition.</p>}
      <p className="muted">Confident, unique matches receive the host's name and photo automatically. Unknown or uncertain voices remain for review.
        New preparation uses current references; older episodes are checked only when you request it below.</p>
      {setup&&recognitionOn(setup)&&<button className="quiet" disabled={busy||setup.hosts.some(h=>h.status==="initializing")}
        onClick={()=>void act(()=>recognize(true))}>Retry known host speech</button>}
      <label>Older prepared episode<select aria-label="Older prepared episode" value={episode} disabled={busy}
        onChange={event=>setEpisode(event.target.value)}><option value="">Choose an episode</option>
        {rows.filter(row=>row.feed===feed&&row.job_id).map(row=><option key={row.job_id} value={row.job_id!}>{row.title}</option>)}
      </select></label>
      {compare&&<p role="status">{compare.status==="setup_required"?"Host voices are not ready yet.":
        compare.status==="complete"?"Known hosts checked. Uncertain voices still need review.":
        ["queued","running"].includes(compare.status)?"Matching known hosts…":`${compare.eligible_groups} eligible voice groups.`}</p>}
      <button className="quiet" disabled={busy||!comparison||!canCompare} onClick={()=>void act(async()=>{
        if(!comparison)return;
        await post(`/jobs/${comparison.id}/hosts/compare`,{revision:comparison.revision});
        setComparison(await api<Job>(`/jobs/${comparison.id}?editor=true`));
      })}>Match hosts in this episode</button>
    </details>
  </section>;
}
