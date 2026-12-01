import {useEffect,useState} from "react";
import {api,Job,post,ShowProfile} from "./types";
import {errorText,LibraryEpisode} from "./libraryTypes";

type HostSample={person_id:string;job_id:string;speaker_id:string;revision:number;title:string};
type HostSetup={feed:string;revision:number;enabled:boolean;auto_reuse_hosts_enabled:boolean;setup_complete:boolean;host_fingerprint_consent:boolean;
  consent_required:boolean;hosts:{person_id:string;name:string;status:string;reason:string;usable_reference_count:number;
    candidates:HostSample[];references?:{id:string;title:string;seconds:number;usable:boolean;reason:string}[]}[]};

export default function ShowPeople({feed,rows}:{feed:string;rows:LibraryEpisode[]}) {
  const [profile,setProfile]=useState<ShowProfile>(),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const [name,setName]=useState(""),[rights,setRights]=useState(false);
  const [setup,setSetup]=useState<HostSetup>(),[samples,setSamples]=useState<Record<string,string>>({});
  const [episode,setEpisode]=useState(""),[comparison,setComparison]=useState<Job>(),[notice,setNotice]=useState("");
  async function load(){
    const [people,hosts]=await Promise.all([api<ShowProfile>(`/library/people?feed=${encodeURIComponent(feed)}`),
      api<HostSetup>(`/shows/hosts/setup?feed=${encodeURIComponent(feed)}`)]);
    setProfile(people);setSetup(hosts);
  }
  useEffect(()=>{void load().catch(error=>setError(errorText(error)));},[feed]);
  useEffect(()=>{
    if(busy||!setup?.hosts.some(host=>host.status==="initializing"))return;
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
  async function hostSettings(changes:Partial<ShowProfile>){
    if(!profile)return;
    const previous=profile,updated={...profile,...changes};
    setProfile(updated);
    try {
      setProfile(await post<ShowProfile>("/shows/hosts",{feed,revision:profile.revision,
        voice_matching_enabled:!!updated.voice_matching_enabled,
        auto_reuse_hosts_enabled:!!updated.auto_reuse_hosts_enabled,
        recurring_hosts:updated.people.filter(person=>person.recurring_host).map(person=>person.id)}));
    } catch(error){setProfile(previous);throw error;}
  }
  const pending=setup?.hosts.filter(host=>!["ready","initializing"].includes(host.status)&&host.candidates.length)||[];
  const selectedSamples=pending.map(host=>host.candidates.find(sample=>sample.speaker_id===samples[host.person_id])||host.candidates[0]);
  const compare=comparison?.voice_matching?.comparison;
  return <section className="panel"><h2>People</h2>
    <p className="muted">Reusable, permissioned photos for this podcast. Saving someone here never claims they attended an episode.
      Match a voice in an episode after listening. Every confirmed episode person with a photo gets one tile.</p>
    {error&&<p className="error" role="alert">{error}</p>}
    {notice&&<p role="status">{notice}</p>}
    {!setup&&<button className="quiet" disabled={busy} onClick={()=>void act(load)}>Refresh host setup</button>}
    <div className="people-library">{profile?.people.map(person=><article key={person.id}>
      <img alt={person.name} src={`/api/library/people/${person.id}/portrait?feed=${encodeURIComponent(feed)}`}/>
      <h3>{person.name}</h3>{person.recurring_host&&<span className="badge">Recurring host</span>}
      <label className="check"><input type="checkbox" checked={!!person.recurring_host} disabled={busy}
        onChange={event=>void act(()=>hostSettings({people:profile.people.map(item=>item.id===person.id?
          {...item,recurring_host:event.target.checked}:item)}))}/>Recurring host</label>
      {setup?.hosts.filter(host=>host.person_id===person.id).map(host=><div key={host.person_id} className="host-reference-status">
        <p role="status">{host.status==="ready"?`Voice ready · ${host.usable_reference_count} usable local example${host.usable_reference_count===1?"":"s"}`:
          host.status==="initializing"?"Preparing a local voice example…":host.reason}</p>
        {host.candidates.length>0&&!["ready","initializing"].includes(host.status)&&<label>Confirmed example for {person.name}
          <select aria-label={`Confirmed example for ${person.name}`} disabled={busy} value={samples[person.id]||host.candidates[0].speaker_id}
            onChange={event=>setSamples({...samples,[person.id]:event.target.value})}>
            {host.candidates.map((sample,index)=><option key={`${sample.job_id}:${sample.speaker_id}`} value={sample.speaker_id}>
              {sample.title} · example {index+1}</option>)}
          </select></label>}
        {!!host.references?.length&&<details><summary>Saved voice examples</summary>{host.references.map(reference=><div key={reference.id}>
          <p>{reference.title} · {Math.round(reference.seconds)}s · {reference.usable?"Current":reference.reason}</p>
          <button className="quiet" disabled={busy} onClick={()=>void act(async()=>{
            await api(`/shows/hosts/references/${reference.id}`,{method:"DELETE",body:JSON.stringify({feed,revision:setup.revision})});
          })}>Remove voice example from {reference.title}</button>
        </div>)}</details>}
      </div>)}
      <button className="quiet" disabled={busy} onClick={()=>void act(async()=>{
        setProfile(await api(`/library/people/${person.id}`,{method:"DELETE",
          body:JSON.stringify({feed,revision:profile.revision})}));
      })}>Remove saved {person.name}</button>
    </article>)}</div>
    {profile&&!profile.people.length&&<p>No saved people yet. Add a person, then match their real voice in an episode.</p>}
    {profile&&<section className="host-setup"><h3>One-time local recurring-host setup</h3>
      <button className="quiet" disabled={busy} onClick={()=>void act(async()=>{})}>Refresh host setup</button>
      <p className="muted">These permissions are saved once for this podcast, not enabled again in each episode.
        A clean, human-confirmed voice example is needed for each host. Photos and names alone never prove attendance.</p>
      <label className="check"><input type="checkbox" checked={!!profile.voice_matching_enabled} disabled={busy}
        onChange={event=>void act(()=>hostSettings({voice_matching_enabled:event.target.checked,
          ...(!event.target.checked?{auto_reuse_hosts_enabled:false}:{})}))}/>
        Enable local voice comparisons for this podcast</label>
      <label className="check"><input type="checkbox" checked={!!profile.auto_reuse_hosts_enabled}
        disabled={busy||!profile.voice_matching_enabled}
        onChange={event=>void act(()=>hostSettings({auto_reuse_hosts_enabled:event.target.checked}))}/>
        I permit strong confirmed host voice evidence to be reused across episodes of this podcast.</label>
      <p className="muted">Off by default. This authorizes no blanket historical scan, schedule or upload. Guests, absent hosts and uncertain/noisy
        matches are never filled in by expectation. A substantial unresolved voice holds only its episode.
        Disable this permission or remove a saved voice reference at any time; existing exports stay unchanged.</p>
      {setup&&<label className="check"><input type="checkbox" checked={!!setup.host_fingerprint_consent}
        disabled={busy||!setup.enabled} onChange={event=>void act(async()=>{
          await post("/shows/hosts/fingerprint-consent",{feed,revision:setup.revision,enabled:event.target.checked});
        })}/>Automatically save clean, human-confirmed host examples for this podcast</label>}
      {!!pending.length&&setup?.enabled&&setup.auto_reuse_hosts_enabled&&<>
        <p>Save one short local voice fingerprint per host from the confirmed examples above.
          This permission stays with this podcast; inferred matches never become training examples.
          Only these selected samples are read. Unusable audio remains an explicit setup exception.</p>
        <button disabled={busy} onClick={()=>void act(async()=>{
          await post("/shows/hosts/setup",{feed,revision:setup.revision,consent:true,persist_consent:true,
            samples:selectedSamples.map(({person_id,job_id,speaker_id,revision})=>({person_id,job_id,speaker_id,revision}))});
          setNotice("Selected host examples queued locally. No render, scan of historical audio or upload was started.");
        })}>Save host voice examples for this podcast</button>
      </>}
      {setup?.setup_complete&&<p className="success" role="status">Host voice setup complete. Newly prepared episodes reuse this setup automatically.</p>}
      {setup?.enabled&&setup.auto_reuse_hosts_enabled&&<details><summary>Check hosts in an older prepared episode</summary>
        <p className="muted">Use the same saved permission and current references for one selected episode.
          Only eligible voice groups are compared; uncertain voices remain for review. No render or upload.</p>
        <label>Prepared episode<select aria-label="Prepared episode" value={episode} disabled={busy} onChange={event=>setEpisode(event.target.value)}>
          <option value="">Choose an episode</option>
          {rows.filter(row=>row.feed===feed&&row.job_id).map(row=><option key={row.job_id} value={row.job_id!}>{row.title}</option>)}
        </select></label>
        {comparison&&compare&&<p role="status">{compare.status==="setup_required"?"Save usable host examples first.":
          compare.status==="complete"?"Current host comparisons are complete. Uncertain voices still need a decision.":
          ["queued","running"].includes(compare.status)?"Comparing saved host voices locally…":
          `${compare.eligible_groups} eligible voice group${compare.eligible_groups===1?"":"s"} (up to ${compare.group_limit} per check).`}</p>}
        <button className="quiet" disabled={busy||!comparison||compare?.status!=="eligible"}
          onClick={()=>void act(async()=>{
            if(!comparison)return;
            await post(`/jobs/${comparison.id}/hosts/compare`,{revision:comparison.revision});
            setComparison(await api<Job>(`/jobs/${comparison.id}?editor=true`));
            setNotice("Host comparison requested for the selected episode only.");
          })}>Compare saved hosts for this episode</button>
      </details>}
    </section>}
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
