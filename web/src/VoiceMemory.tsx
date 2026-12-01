import {useState} from "react";
import {api,Job,post} from "./types";

type Props={job:Job;busy:boolean;action:(work:()=>Promise<void>)=>Promise<void>;
  flush:()=>Promise<Job|undefined>;receive:(job:Job)=>void;referencesOnly?:boolean};

export default function VoiceMemory({job,busy,action,flush,receive,referencesOnly=false}:Props) {
  const [consent,setConsent]=useState(false);
  const state=job.voice_matching,people=job.show_profile?.people || [];
  const active=job.tasks?.some(task=>["queued","running"].includes(task.status));
  const disabled=busy || active;
  const hosts=people.filter(person=>person.recurring_host).map(person=>person.id);
  async function settings(enabled:boolean,recurring_hosts:string[]) {
    await action(async()=>{
      const saved=await flush();if(!saved)return;
      receive(await post<Job>(`/jobs/${saved.id}/voice-settings`,
        {revision:saved.show_profile!.revision,enabled,recurring_hosts}));
    });
  }
  async function analyze(speaker_id="") {
    await action(async()=>{
      const saved=await flush();if(!saved)return;
      receive(await post<Job>(`/jobs/${saved.id}/voices/analyze`,
        {revision:saved.revision,speaker_id,consent:!!speaker_id && consent}));
      setConsent(false);
    });
  }
  return <details className="voice-memory"><summary>{referencesOnly?"Manage saved local voice evidence":"Remember voices across this podcast (optional)"}</summary>
    <p className="muted">Uses the installed local voice model, not faces or an external service. Saved references contain
      voice fingerprints and the episode/fragment they came from, not copied audio. Suggestions never assign a
      name, photo or upload approval. New guests and absent hosts can remain unmatched.</p>
    {state?.auto_reuse_hosts_enabled&&<p className="muted">You separately permitted strong recurring-host evidence reuse
      in People. Its confirmed matches are explained beside each episode voice and remain correctable.</p>}
    {referencesOnly&&<p className="muted">Host setup and reuse permission live in the podcast's People tab.
      Save permissioned evidence from a confirmed person's voice card above.</p>}
    {!referencesOnly&&<><label className="check"><input type="checkbox" checked={!!state?.enabled} disabled={disabled}
      onChange={event=>void settings(event.target.checked,hosts)}/>Use local voice-match suggestions for this podcast</label>
    {!!people.length && <fieldset><legend>Recurring hosts - expectation, not identity proof</legend>
      {people.map(person=><label className="check" key={person.id}><input type="checkbox"
        checked={!!person.recurring_host} disabled={disabled} onChange={event=>void settings(!!state?.enabled,
          event.target.checked?[...hosts,person.id]:hosts.filter(id=>id!==person.id))}/>{person.name}</label>)}
      <p className="muted">Hosts are listed first; names and expected attendance never relax acoustic checks.</p>
    </fieldset>}</>}
    {!referencesOnly&&state?.enabled && <>
      <button disabled={disabled || !state.references.some(ref=>ref.usable)}
        onClick={()=>void analyze()}>Compare unmatched voices locally</button>
      <p className="muted">Newly detected episodes compare automatically when references exist. Existing
        recordings are analyzed only when you request it. Remote/noisy conditions may need their own confirmed reference.</p>
      <label className="check"><input type="checkbox" checked={consent} disabled={disabled}
        onChange={event=>setConsent(event.target.checked)}/>I have permission to save local voice fingerprints
        from the confirmed fragments I choose below.</label>
      {job.speakers?.filter(group=>group.person_id && group.confirmed && group.portrait_confirmed).map(group=>
        <button className="quiet" key={group.id} disabled={disabled || !consent}
          onClick={()=>void analyze(group.id)}>Remember {group.label} as {group.name} locally</button>)}
    </>}
    {!!state?.references.length && <ul>{state.references.map(ref=><li key={ref.id}>
      {people.find(person=>person.id===ref.person_id)?.name || "Removed person"}: {ref.title} / {ref.speaker_label},
      {" "}{Math.round(ref.seconds)} seconds{ref.usable?"":" (no longer eligible)"}.
      <button className="quiet" disabled={disabled} onClick={()=>void action(async()=>{
        const saved=await flush();if(!saved)return;
        receive(await api<Job>(`/jobs/${saved.id}/voice-references/${ref.id}`,{method:"DELETE"}));
      })}>Remove this voice reference</button>
    </li>)}</ul>}
    {!!state?.cached_groups && <p>{state.cached_groups} cached episode voice comparisons.
      <button className="quiet" disabled={disabled} onClick={()=>void action(async()=>{
        const saved=await flush();if(!saved)return;
        receive(await api<Job>(`/jobs/${saved.id}/voice-cache`,{method:"DELETE"}));
      })}>Clear episode voice fingerprints</button></p>}
    <p className="muted">At least six seconds in two clean windows; up to three references per person.
      Turning matching off clears comparison fingerprints but keeps chosen references until you remove them.
      Deleting a podcast person removes their references.
      {state?.enabled && " Matching uses cosine similarity, not a calibrated identity probability."}</p>
  </details>;
}
