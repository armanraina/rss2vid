import {useEffect, useState} from "react";
import {api, post} from "./types";

type Channel = {id:string; title:string};
type Rule = {feed:string; enabled:number; channel:string; kids:number; last_scan:number|null; scan_error:string};
type Item = {id:string; origin:string; feed:string; title:string; status:string; message:string;
  transfer_id:string|null; transfer_status:string|null};
type State = {feeds:Rule[]; items:Item[]};
const errorText = (error:unknown) => error instanceof Error ? error.message : String(error);

function Enrollment({feed,refresh,expectedChannel}:{feed:string;refresh:()=>void;expectedChannel?:string}) {
  const [channel,setChannel] = useState<Channel|null>(null);
  const [rights,setRights] = useState(false), [privateOnly,setPrivateOnly] = useState(false);
  const [audience,setAudience] = useState(""), [language,setLanguage] = useState("en");
  const [message,setMessage] = useState(""), [busy,setBusy] = useState(false);
  async function connect() {
    setBusy(true);setMessage("");setRights(false);setPrivateOnly(false);setChannel(null);
    try {
      const {channel} = await api<{channel:Channel|null}>("/youtube/status");
      if(channel&&expectedChannel!==undefined&&channel.id!==expectedChannel) {
        setMessage("The connected channel does not match this podcast's saved destination. Correct the account or destination above first.");
      } else setChannel(channel);
      if (!channel) setMessage("Open podcast Settings / YouTube account / Connect YouTube first.");
    } catch (e) {setMessage(errorText(e));} finally {setBusy(false);}
  }
  async function enroll() {
    if (!channel) return;
    setBusy(true);setMessage("");
    try {
      await post("/batch/enable",{feed,channel:channel.id,made_for_kids:audience==="yes",language,
        rights_confirmed:rights,private_uploads:privateOnly});
      refresh();
    } catch (e) {setMessage(errorText(e));} finally {setBusy(false);}
  }
  return <fieldset disabled={busy}>
    <legend>Enroll this feed for private uploads</legend>
    <p>{feed}</p>
    <p>Save a rights-confirmed show profile first. Enabling records the current feed without uploading its history.
      Only later episodes with a verified publication date are eligible.</p>
    {expectedChannel===""&&<p>Choose a verified podcast destination above before authorizing a policy.</p>}
    <button type="button" disabled={expectedChannel===""} onClick={connect}>Check policy channel</button>
    {channel && <>
      <p>Channel: <strong>{channel.title}</strong> ({channel.id})</p>
      <label>Spoken language (ISO code)<input value={language} maxLength={3}
        onChange={e=>setLanguage(e.target.value)}/></label>
      <label>Are these episodes made for kids?<select value={audience} onChange={e=>setAudience(e.target.value)}>
        <option value="">Choose audience</option><option value="yes">Yes</option><option value="no">No</option>
      </select></label>
      <label><input type="checkbox" checked={rights} onChange={e=>setRights(e.target.checked)}/>
        I have rights to adapt and upload this feed's recordings and artwork.</label>
      <label><input type="checkbox" checked={privateOnly} onChange={e=>setPrivateOnly(e.target.checked)}/>
        Automatically upload new full episodes privately to this channel. I will review in YouTube Studio.</label>
      <button type="button" disabled={!rights || !privateOnly || !audience || !/^[a-z]{2,3}$/.test(language)}
        onClick={enroll}>Enable for new episodes only</button>
    </>}
    {message && <p role="status">{message}</p>}
  </fieldset>;
}

export default function BatchPanel({feed,policyOnly=false,expectedChannel}:{
  feed:string;policyOnly?:boolean;expectedChannel?:string;
}) {
  const [state,setState] = useState<State|null>(null), [loadError,setLoadError] = useState("");
  const [actionError,setActionError] = useState(""), [busy,setBusy] = useState(false);
  const [revision,setRevision] = useState(0);
  const refresh = () => setRevision(n=>n+1);
  useEffect(()=>{
    const controller = new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const next = await api<State>("/batch",{signal:controller.signal});
        if (!controller.signal.aborted) {setState(next);setLoadError("");}
      } catch (e) {if (!controller.signal.aborted) setLoadError(errorText(e));}
      if (!controller.signal.aborted) timer=setTimeout(read,5000);
    }
    read();
    return ()=>{controller.abort();clearTimeout(timer);};
  },[revision]);
  async function action(path:string,body:unknown) {
    setBusy(true);setActionError("");
    try {await post(path,body);refresh();}
    catch(e){setActionError(errorText(e));} finally {setBusy(false);}
  }
  return <section className="panel" aria-label="Batch processing and daily feeds">
    <h2>{policyOnly?"Optional private-publishing policy":"Batch processing and daily feeds"}</h2>
    <p>Manual batches render locally for review; they never upload. Scheduled episodes upload privately only.
      Install or remove the daily task in Setup Studio. The computer must be on and signed in.</p>
    {(actionError || loadError) && <p role="alert">{actionError || loadError}</p>}
    {state && <>
      {state.feeds.filter(r=>r.enabled&&(!policyOnly||r.feed===feed)).map(rule=><div key={rule.feed}>
        <strong>{rule.feed}</strong> &mdash; private uploads to {rule.channel}. Last scan: {rule.last_scan ?
          new Date(rule.last_scan*1000).toLocaleString() : "not yet run"}.
        {rule.scan_error && <p role="alert">{rule.scan_error}</p>}
        <button type="button" disabled={busy} onClick={()=>action("/batch/disable",{feed:rule.feed})}>
          Disable feed and stop pending uploads</button>
      </div>)}
      {feed && !state.feeds.some(r=>r.enabled && r.feed===feed) &&
        <Enrollment key={feed} feed={feed} refresh={refresh} expectedChannel={expectedChannel}/>}
      {!policyOnly&&<><h3>Episode queue</h3>
      {state.items.length===0 ? <p>No episodes queued.</p> : <ul>{state.items.map(i=><li key={i.id}>
        <strong>{i.title}</strong> &mdash; {i.origin==="manual" ? "Local batch" : "Daily feed"}: {i.status}.
        {i.message && ` ${i.message}`} {i.transfer_id && ` Private transfer: ${i.transfer_status} (local receipt ${i.transfer_id}).`}
        {i.status==="failed" && <button type="button" disabled={busy} onClick={()=>action(`/batch/${i.id}/retry`,{})}>
          Retry after resolving error</button>}
      </li>)}</ul>}</>}
    </>}
  </section>;
}
