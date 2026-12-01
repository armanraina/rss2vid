import {useEffect, useState} from "react";
import {api, Artifact, post} from "./types";

type Channel = {id:string; title:string};
type Account = {configured:boolean; channel:Channel|null; message:string};
type Visibility = "private"|"unlisted"|"public";
type Metadata = {channel_id:string; title:string; description:string; visibility:Visibility; made_for_kids:boolean};
type Transfer = {id:string; status:string; sent:number; total:number; video_id:string|null; message:string|null;
  mode:string|null; metadata:Metadata|null; task:{status:string; message:string; progress:number}|null};
type Props = {artifact?:Artifact; beforeUpload?:()=>Promise<unknown>;
  destination?:{channel_id:string;channel_title:string}|null;requireDestination?:boolean;initialOpen?:boolean};

export default function YouTubePanel({artifact,beforeUpload,destination,requireDestination=false,initialOpen=false}:Props) {
  const [open,setOpen]=useState(initialOpen), [account,setAccount]=useState<Account|null>(null);
  const [transfer,setTransfer]=useState<Transfer|null>(null), [terms,setTerms]=useState(false);
  const [title,setTitle]=useState(Array.from(artifact?.snapshot.title??"").slice(0,100).join("")), [description,setDescription]=useState("");
  const [visibility,setVisibility]=useState<Visibility>("private"), [kids,setKids]=useState("");
  const [busy,setBusy]=useState(false), [error,setError]=useState(""), [version,refresh]=useState(0);
  const id=artifact?.id;
  useEffect(()=>{
    if(!open)return;
    let active=true, timer:ReturnType<typeof setTimeout>;
    const load=async(first:boolean)=>{
      try {
        const status=await api<Account>("/youtube/status");
        const result=id && status.channel
          ? await api<{transfer:Transfer|null}>(`/youtube/artifacts/${id}`) : {transfer:null};
        if(!active)return;
        setAccount(status);setTransfer(result.transfer);
        const m=result.transfer?.metadata;
        if(first && m) {
          setTitle(m.title);setDescription(m.description);setVisibility(m.visibility);setKids(m.made_for_kids?"yes":"no");
        }
        if(result.transfer && ["queued","running"].includes(result.transfer.task?.status??""))
          timer=setTimeout(()=>void load(false),1500);
      } catch(e) { if(active)setError(e instanceof Error?e.message:String(e)); }
    };
    void load(true);return ()=>{active=false;clearTimeout(timer);};
  },[open,id,version]);
  async function act(work:()=>Promise<unknown>) {
    setBusy(true);setError("");
    try {await work();} catch(e) {setError(e instanceof Error?e.message:String(e));}
    finally {setBusy(false);refresh(v=>v+1);}
  }
  const task=transfer?.task, running=task && ["queued","running"].includes(task.status);
  const verified=artifact && !artifact.sample && !artifact.stale && artifact.decision==="approved";
  const accepted=transfer?.status==="uploaded", ambiguous=transfer?.status==="check_studio" ||
    (transfer?.status==="starting" && !running);
  const correctDestination=!requireDestination||!!destination?.channel_id&&destination.channel_id===account?.channel?.id;
  return <details open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary>{artifact?"Upload to YouTube":"YouTube account"}</summary>
    {open && <div>
      {error && <p role="alert">{error}</p>}
      {!account ? <p>Loading YouTube settings…</p> : !account.channel ? <>
        {!account.configured && <p>{account.message}. In <a href="https://console.cloud.google.com/apis/library/youtube.googleapis.com"
          target="_blank" rel="noreferrer">Google Cloud</a> enable YouTube Data API v3 and create a Desktop app client.
          No API key, Copilot, or password is needed here.</p>}
        <p>RSS2Vid uses YouTube API Services. Google receives your chosen video and metadata only on an
          upload you authorize. Your channel name, ID, upload receipts and Windows-protected grant stay on
          this PC. RSS2Vid Studio periodically rechecks a connected grant with Google and forgets remote receipt
          details after 30 days. Disconnect removes this app's grant and remote IDs locally, not your YouTube videos.
          You can also remove access in <a href="https://myaccount.google.com/connections" target="_blank" rel="noreferrer">Google Account</a>.</p>
        <label><input type="checkbox" checked={terms} onChange={e=>setTerms(e.target.checked)} /> I agree to this privacy notice and the <a href="https://www.youtube.com/t/terms" target="_blank" rel="noreferrer">YouTube Terms of Service</a>. See <a href="https://policies.google.com/privacy" target="_blank" rel="noreferrer">Google's privacy policy</a>.</label>
        <button type="button" disabled={busy||!terms||!account.configured}
          onClick={()=>void act(()=>post("/youtube/connect",{terms_accepted:true}))}>Connect YouTube</button>
      </> : <>
        <p>Connected to <strong>{account.channel.title}</strong> · {account.channel.id}</p>
        {!correctDestination&&<p role="alert">{destination?.channel_id?
          `This podcast is assigned to ${destination.channel_title} (${destination.channel_id}), not the connected channel. Connect the correct account or explicitly change this podcast's destination in Settings.`:
          "Choose this podcast's verified YouTube destination in Settings first. Local preparation, review and export remain available."}</p>}
        {!artifact && <button type="button" disabled={busy}
          onClick={()=>void act(()=>post("/youtube/disconnect"))}>Disconnect YouTube</button>}
        {artifact && !verified && <p>Watch and approve this current final version before uploading it.</p>}
        {transfer && <p role="status">{accepted ? "Video accepted by YouTube." :
          ambiguous ? (transfer.message||"Transfer outcome unknown.") :
          transfer.status==="manual_only" ? "Previous attempt cleared. Confirm a new manual upload." :
          `${task?.status??transfer.status}: ${task?.message||transfer.message||"Waiting"}`}
          {running && transfer.total>0 && ` (${Math.round(100*transfer.sent/transfer.total)}%)`}
          {accepted && transfer.video_id && <> <a href={`https://studio.youtube.com/video/${encodeURIComponent(transfer.video_id)}/edit`}
            target="_blank" rel="noreferrer">Review processing and visibility in YouTube Studio</a></>}
          {ambiguous && <> Check <a href="https://studio.youtube.com/" target="_blank" rel="noreferrer">YouTube Studio</a> before trying another upload.</>}</p>}
        {verified && ambiguous && !running && <button type="button" disabled={busy}
          onClick={()=>void act(()=>post(`/youtube/artifacts/${id}/reconcile`))}>I checked YouTube Studio: no copy exists</button>}
        {verified && correctDestination && !accepted && !ambiguous && !running && <fieldset disabled={busy}>
          <label>Video title<input value={title} onChange={e=>setTitle(e.target.value)} /></label>
          <label>Description<textarea value={description} onChange={e=>setDescription(e.target.value)}/></label>
          <label>Visibility<select value={visibility} onChange={e=>setVisibility(e.target.value as Visibility)}>
            <option value="private">Private</option><option value="unlisted">Unlisted</option><option value="public">Public</option>
          </select></label>
          <label>Is this video made for kids?<select value={kids} onChange={e=>setKids(e.target.value)}>
            <option value="">Choose audience</option><option value="yes">Yes</option><option value="no">No</option>
          </select></label>
          <p>Only this reviewed MP4 and the details above go to YouTube. Confirm you have the rights to upload it.</p>
          <button type="button" disabled={!title.trim()||!kids} onClick={()=>void act(async()=>{
            await beforeUpload?.();
            await post(`/youtube/artifacts/${id}/upload`,{channel_id:account.channel!.id,title,description,
              visibility,made_for_kids:kids==="yes"});
          })}>{transfer?"Confirm and resume upload":"Confirm upload"} · {visibility}</button>
        </fieldset>}
      </>}
      {busy && <p role="status">Complete the Windows or Google confirmation. Nothing is posted by opening this panel.</p>}
    </div>}
  </details>;
}
