import {useEffect,useState} from "react";
import {api} from "./types";

type Photo={id:string;kind:"commons"|"artwork"|"camera";thumbnail:string;title:string;
  author:string;license:string;source_url:string;license_url:string};
type Choices={items:Photo[];message:string};
type Props={jobId:string;speakerId:string;name:string;rights:boolean;disabled:boolean;
  choose:(candidate:string)=>Promise<void>};

export default function PhotoSuggestions({jobId,speakerId,name,rights,disabled,choose}:Props) {
  const [choices,setChoices]=useState<Choices|null>(null),[error,setError]=useState("");
  const [loading,setLoading]=useState(false),[retry,setRetry]=useState(0);
  const queryName=name.trim();
  useEffect(()=>{
    setChoices(null);setError("");setLoading(false);
    if(queryName.length<3||disabled)return;
    const controller=new AbortController();
    let active=true;
    const timer=setTimeout(()=>{
      setLoading(true);
      const query=new URLSearchParams({name:queryName,speaker_id:speakerId,...(retry?{refresh:"true"}:{})});
      void api<Choices>(`/jobs/${jobId}/photos?${query}`,{signal:controller.signal})
        .then(value=>{if(active)setChoices(value);})
        .catch(reason=>{if(active)setError(reason instanceof Error?reason.message:String(reason));})
        .finally(()=>{if(active)setLoading(false);});
    },450);
    return ()=>{active=false;clearTimeout(timer);controller.abort();};
  },[jobId,speakerId,queryName,disabled,retry]);
  const commons=choices?.items.filter(item=>item.kind==="commons")||[];
  const others=choices?.items.filter(item=>item.kind!=="commons")||[];
  const tiles=(items:Photo[])=><div className="photo-suggestions">
    {items.map((item,index)=><figure key={item.id}>
      <img alt={`Photo suggestion ${index+1}`} src={item.thumbnail} referrerPolicy="no-referrer" loading="lazy"/>
      <figcaption>{item.kind==="commons"?<>
        <a href={item.source_url} target="_blank" rel="noreferrer">Wikimedia Commons</a>
        <span>{item.author||"Public domain"}</span>
        <a href={item.license_url} target="_blank" rel="noreferrer">{item.license}</a>
      </>:item.title}</figcaption>
      <button type="button" disabled={disabled||!rights} onClick={()=>void choose(item.id)}>
        {item.kind==="commons"?`Use photo ${index+1}`:item.kind==="camera"?"Use frame":"Use artwork"}</button>
    </figure>)}
  </div>;
  if(queryName.length<3)return null;
  return <section aria-label="Photo suggestions">
    {loading&&<p className="muted" role="status">Finding photos…</p>}
    {(error||choices?.message)&&<p role="status">{error||choices?.message}{" "}
      <button type="button" className="quiet" disabled={disabled} onClick={()=>setRetry(value=>value+1)}>Retry photos</button></p>}
    {commons.length>0&&tiles(commons)}
    {others.length>0&&<details><summary>Other photo sources</summary>{tiles(others)}</details>}
    {choices&&!choices.items.length&&!choices.message&&<p className="muted">No suitable photos found. Upload one below.</p>}
  </section>;
}
