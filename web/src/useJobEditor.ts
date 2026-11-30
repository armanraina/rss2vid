import {useEffect,useRef,useState} from "react";
import {api,ApiError,Job} from "./types";

const fields=(job:Job)=>({title:job.title,language:job.language,cues:job.cues,clips:job.clips,
  brand:job.brand,speakers:job.speakers,visual:job.visual,audio_mode:job.audio_mode || "inherit",
  show_branding:job.show_branding || "episode",icon_mode:job.icon_mode});
const key=(id:string)=>`rss2vid:draft:${id}`;

export function useJobEditor(onError:(message:string)=>void) {
  const [job,setJob]=useState<Job>();
  const [dirty,setDirty]=useState(false);
  const [saving,setSaving]=useState(false);
  const [failed,setFailed]=useState(false);
  const current=useRef<Job|undefined>(undefined);
  const dirtyRef=useRef(false);
  const version=useRef(0);
  const paused=useRef(false);
  const conflict=useRef(false);
  const pending=useRef<Promise<Job | undefined>|undefined>(undefined);
  const errorRef=useRef(onError);errorRef.current=onError;
  function backup(value:Job) {
    try {localStorage.setItem(key(value.id),JSON.stringify({id:value.id,revision:value.revision,fields:fields(value)}));}
    catch(error) {errorRef.current(`Browser draft backup failed: ${String(error)}. Keep this page open until saved.`);}
  }
  function change(update:Partial<Job>) {
    if (!current.current) return;
    current.current={...current.current,...update};
    version.current++;dirtyRef.current=true;setDirty(true);
    if (!conflict.current) {paused.current=false;setFailed(false);}
    backup(current.current);setJob(current.current);
  }
  function receive(value:Job) {
    if (!dirtyRef.current && current.current?.id===value.id && value.revision>=current.current.revision) {
      current.current=value;setJob(value);
    }
  }
  function load(value:Job,discard=false) {
    if (discard) localStorage.removeItem(key(value.id));
    current.current=value;dirtyRef.current=false;version.current=0;
    paused.current=false;conflict.current=false;setFailed(false);setDirty(false);
    const draft=localStorage.getItem(key(value.id));
    if (draft) {
      try {
        const saved=JSON.parse(draft);
        if (saved.id!==value.id || !Number.isInteger(saved.revision) || !saved.fields ||
          typeof saved.fields!=="object" || typeof saved.fields.title!=="string" ||
          !Array.isArray(saved.fields.cues) || !Array.isArray(saved.fields.clips) || !saved.fields.brand ||
          (saved.fields.speakers!==undefined && !Array.isArray(saved.fields.speakers)) ||
          (saved.fields.visual && !Array.isArray(saved.fields.visual.featured)) || Object.keys(saved.fields).some(
            field=>!["title","language","cues","clips","brand","speakers","visual","audio_mode","show_branding","icon_mode"].includes(field)) ||
          (saved.fields.icon_mode!==undefined && !["auto","custom","none"].includes(saved.fields.icon_mode)) ||
          (saved.fields.show_branding!==undefined && !["show","episode"].includes(saved.fields.show_branding)) ||
          (saved.fields.audio_mode!==undefined &&
            !["inherit","original","light"].includes(saved.fields.audio_mode)))
          throw new Error("Invalid local draft format");
        current.current={...value,...saved.fields,revision:saved.revision};
        dirtyRef.current=true;setDirty(true);version.current=1;
        if (saved.revision!==value.revision) {
          paused.current=true;conflict.current=true;setFailed(true);
          errorRef.current("Recovered edits conflict with the saved version. Download your draft or explicitly reload; nothing was overwritten.");
        }
      } catch(error) {
        paused.current=true;setFailed(true);
        errorRef.current(`Cannot recover browser draft: ${String(error)}. The saved job is unchanged.`);
      }
    }
    setJob(current.current);
    return current.current;
  }
  async function flush():Promise<Job | undefined> {
    if (pending.current) {await pending.current;return flush();}
    if (conflict.current) throw new Error("Another edit changed this job. Download your draft or reload before continuing.");
    if (!dirtyRef.current) return current.current;
    const work=async()=>{
      setSaving(true);
      try {
        while (dirtyRef.current && current.current) {
          const draft=current.current, sent=version.current;
          const saved=await api<Job>(`/jobs/${draft.id}`,{method:"PATCH",
            body:JSON.stringify({revision:draft.revision,...fields(draft)})});
          const response={...draft,...saved};
          if (version.current===sent) {
            current.current=response;dirtyRef.current=false;setDirty(false);
            localStorage.removeItem(key(draft.id));
          } else {
            current.current={...response,...fields(current.current),revision:saved.revision};
            backup(current.current);
          }
          setJob(current.current);setFailed(false);paused.current=false;
        }
        return current.current;
      } catch(error) {
        paused.current=true;conflict.current=error instanceof ApiError && error.status===409;
        setFailed(true);errorRef.current(`Edits not saved: ${error instanceof Error?error.message:String(error)}`);
        throw error;
      } finally {setSaving(false);}
    };
    const promise=work();pending.current=promise;
    try {return await promise;}
    finally {if(pending.current===promise)pending.current=undefined;}
  }
  useEffect(()=>{
    if (!dirty || paused.current) return;
    const timer=setTimeout(()=>{void flush().catch(error=>errorRef.current(
      `Edits not saved: ${error instanceof Error?error.message:String(error)}`));},800);
    return ()=>clearTimeout(timer);
  },[job,dirty]);
  useEffect(()=>{
    const protect=(event:BeforeUnloadEvent)=>{if(dirtyRef.current){event.preventDefault();event.returnValue="";}};
    window.addEventListener("beforeunload",protect);
    return ()=>window.removeEventListener("beforeunload",protect);
  },[]);
  return {job,dirty,saving,failed,dirtyRef,change,receive,load,flush};
}
