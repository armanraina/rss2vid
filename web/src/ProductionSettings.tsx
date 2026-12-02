import {lazy,Suspense,useEffect,useRef,useState} from "react";
import {api,Job,post} from "./types";
import {Channel,errorText,Production,ProductionValue} from "./libraryTypes";
import NumberingSettings from "./NumberingSettings";
import YouTubePanel from "./YouTubePanel";
import CoverColors from "./CoverColors";

const BatchPanel=lazy(()=>import("./BatchPanel"));
const TranscriptionWords=lazy(()=>import("./TranscriptionWords"));
const CameraPositions=lazy(()=>import("./CameraPositions"));
const fields:{key:string;label:string;options?:[string,string][];type?:string}[]=[
  {key:"preset",label:"Video look",options:[["studio_ring","Studio Ring"],["margin_notes","Margin Notes"],["classic","Classic waveform"]]},
  {key:"background",label:"Background",type:"color"},{key:"accent",label:"Accent",type:"color"},
  {key:"caption_size",label:"Captions",options:[["standard","Standard"],["large","Large"]]},
  {key:"effect",label:"Speaker outline",options:[["soft_rim","Soft rim"],["outline","Outline only"]]},
  {key:"waveform",label:"Waveform",type:"checkbox"},
  {key:"audio_mode",label:"Original audio",options:[["original","Unprocessed original"],["light","Light noise reduction and leveling"]]},
  {key:"icon_mode",label:"Podcast icon",options:[["auto","Use RSS icon automatically"],["none","No icon"]]},
];
const episodeFields=fields.map(field=>field.key==="audio_mode"?{...field,label:"Audio cleanup"}:field);
const cameraFields:typeof fields=[
  {key:"camera_logo",label:"Show logo",type:"checkbox"},
  {key:"camera_names",label:"Confirmed speaker names",type:"checkbox"},
  {key:"camera_titles",label:"Opening and closing titles",type:"checkbox"},
  {key:"camera_frame",label:"Accent frame",type:"checkbox"},
];
const sourceLabel:Record<string,string>={app:"App default",show:"Podcast exception",episode:"Episode override",
  saved_episode:"Previously saved episode choice"};

export default function ProductionSettings({feed,scope="show",job,beforeSave,onChange,disabled=false,onSavingChange,cameraStyleRequest=0}:{
  feed:string;scope?:"app"|"show"|"episode";job?:Job;beforeSave?:()=>Promise<unknown>;onChange?:()=>Promise<void>;
  disabled?:boolean;onSavingChange?:(saving:boolean)=>void;
  cameraStyleRequest?:number;
}) {
  const [settings,setSettings]=useState<Production>(),[error,setError]=useState(""),[busy,setBusy]=useState(false);
  const [account,setAccount]=useState<{channel:Channel|null;message:string}>(),[accountChecked,setAccountChecked]=useState(false);
  const [policy,setPolicy]=useState(false);
  const cameraStyle=useRef<HTMLDetailsElement>(null);
  useEffect(()=>{
    if(cameraStyleRequest&&cameraStyle.current){
      cameraStyle.current.open=true;cameraStyle.current.scrollIntoView({block:"start"});
    }
  },[cameraStyleRequest,!!settings]);
  const query=`scope=${scope}&feed=${encodeURIComponent(feed)}${job?`&job_id=${job.id}`:""}`;
  async function load(){setSettings(await api<Production>(`/library/settings?${query}`));setError("");}
  useEffect(()=>{let active=true;setSettings(undefined);setError("");
    api<Production>(`/library/settings?${query}`).then(value=>{if(active)setSettings(value);})
      .catch(error=>{if(active)setError(errorText(error));});return()=>{active=false;};
  },[query]);
  async function save(values:Record<string,ProductionValue|null>) {
    if(!settings||disabled)return;
    setBusy(true);onSavingChange?.(true);setError("");
    try {
      const saved=await beforeSave?.();
      const revision=scope==="episode"&&saved&&typeof saved==="object"&&"revision" in saved&&typeof saved.revision==="number"?
        saved.revision:settings.revision;
      setSettings(await post<Production>("/library/settings",
        {scope,feed,job_id:job?.id,revision,values}));
      if(scope==="episode" && values.icon_mode==="auto" && job) {
        const fresh=await api<Job>(`/jobs/${job.id}?editor=true`);
        await post(`/jobs/${job.id}/feed-icon`,{revision:fresh.revision});
      }
      await onChange?.();
    } catch(error){setError(errorText(error));}
    finally{setBusy(false);onSavingChange?.(false);}
  }
  function settingRow(field:typeof fields[number],state:Production) {
    return <div className="setting-row" key={field.key}>
      <label>{field.label}{field.options?<select aria-label={field.label} value={String(state.values[field.key])}
        onChange={event=>void save({[field.key]:event.target.value})}>
        {field.key==="icon_mode"&&state.values[field.key]==="custom"&&<option value="custom">Saved custom icon</option>}
        {field.options.map(([value,label])=><option key={value} value={value}>{label}</option>)}</select>:
        <input type={field.type} aria-label={field.label}
          {...(field.type==="checkbox"?{checked:!!state.values[field.key]}:{value:String(state.values[field.key])})}
          onChange={event=>void save({[field.key]:field.type==="checkbox"?event.target.checked:event.target.value})}/>}</label>
      <small>{sourceLabel[state.sources[field.key]]||"App default"}</small>
      {scope!=="app"&&["show","episode","saved_episode"].includes(state.sources[field.key])&&
        (scope==="episode"||state.sources[field.key]==="show")&&
        <button className="quiet" onClick={()=>void save({[field.key]:null})}>
          Reset {field.label.toLowerCase()} to {scope==="show"?"app":"podcast"}</button>}
    </div>;
  }
  return <section className="settings-content" aria-label={`${scope} production settings`}>
    <h2>{scope==="app"?"App defaults":scope==="show"?"Podcast settings":"Episode adjustments"}</h2>
    <p className="muted">{scope==="episode"?"Only this episode changes. Previously saved choices stay explicit until you reset them.":
      scope==="show"?"Exceptions for this podcast. Episodes with explicit saved choices keep them.":
      "Starting values for every podcast. Podcast exceptions and saved episode choices take priority."}</p>
    {error&&<div role="alert" className="error">{error}<button className="quiet" disabled={busy}
      onClick={()=>void load().catch(error=>setError(errorText(error)))}>Reload saved settings</button></div>}
    {!settings ? <button className="quiet" onClick={()=>void load().catch(error=>setError(errorText(error)))}>Retry settings</button>:
      <fieldset disabled={busy||disabled} className="settings-fields">
        {(scope==="episode"?episodeFields:fields).map(field=>settingRow(field,settings))}
        <details ref={cameraStyle}><summary>Camera style</summary>
          {cameraFields.map(field=>settingRow(field,settings))}
          {scope==="episode"&&job&&<Suspense fallback={null}><CameraPositions job={job}
            disabled={busy||disabled} beforeSave={beforeSave} onChange={onChange}/></Suspense>}
        </details>
      </fieldset>}
    {scope==="episode"&&job&&settings&&<CoverColors jobId={job.id} background={String(settings.values.background)}
      accent={String(settings.values.accent)} disabled={busy||disabled} choose={accent=>void save({accent})}/>}
    {scope==="show"&&settings?.numbering&&<NumberingSettings feed={feed} settings={settings.numbering}
      disabled={busy} beforeSave={async()=>{await beforeSave?.();}} onChange={async()=>{await load();await onChange?.();}}/>}
    {scope==="show"&&<Suspense fallback={null}><TranscriptionWords feed={feed} disabled={busy||disabled}/></Suspense>}
    {scope==="show"&&<section className="destination-settings"><h3>Full episode → YouTube</h3>
      <p>{settings?.destination?.channel_id?<>Podcast destination: <strong>{settings.destination.channel_title}</strong>
        <small> {settings.destination.channel_id}</small></>:"No YouTube destination selected. Preparing, reviewing and exporting still work locally."}</p>
      <YouTubePanel/>
      <button className="quiet" disabled={busy} onClick={async()=>{
        setError("");setAccountChecked(true);
        try{setAccount(await api("/youtube/status"));}catch(error){setError(errorText(error));}
      }}>Check connected channel</button>
      {accountChecked&&!account?.channel&&<p className="muted">No verified connected channel. Use the account controls above, or keep working locally.</p>}
      {account?.channel&&<div><p>Connected: <strong>{account.channel.title}</strong> · {account.channel.id}</p>
        <button disabled={busy||settings?.destination?.channel_id===account.channel.id} onClick={async()=>{
          setBusy(true);setError("");
          try{await post("/library/destination",{feed,revision:settings?.destination?.revision||0,
            channel_id:account.channel!.id});await load();await onChange?.();}
          catch(error){setError(errorText(error));}finally{setBusy(false);}
        }}>Use {account.channel.title} for this podcast</button></div>}
      {!!settings?.destination?.channel_id&&<button className="quiet" disabled={busy} onClick={async()=>{
        setBusy(true);setError("");
        try{await post("/library/destination",{feed,revision:settings.destination!.revision,channel_id:""});
          await load();await onChange?.();}catch(error){setError(errorText(error));}finally{setBusy(false);}
      }}>Remove podcast destination (keep local work)</button>}
      <p className="muted">Channel selection never authorizes a transfer. Every manual upload names its destination.
        Instagram delivery is not connected; Reels export locally.</p>
      <details onToggle={event=>setPolicy(event.currentTarget.open)}><summary>Private-publishing policy and recovery</summary>
        {policy&&<Suspense fallback={<p role="status">Loading policy...</p>}><BatchPanel feed={feed}
          policyOnly expectedChannel={settings?.destination?.channel_id||""}/></Suspense>}
      </details>
    </section>}
  </section>;
}
