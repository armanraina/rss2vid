import {useEffect,useRef,useState} from "react";
import {api,ReadCache,time} from "./types";
import {errorText} from "./libraryTypes";
import {pollWhileVisible} from "./visiblePolling";

type Queue={total:number;offset:number;has_more:boolean;items:{
  job_id:string;title:string;name:string;speaker_id:string;total_us:number;remaining:number}[]};

export default function GuestQueue({feed,onOpen}:{feed:string;onOpen:(id:string)=>void}){
  const [value,setValue]=useState<Queue>(),[error,setError]=useState("");
  const [offset,setOffset]=useState(0),[retry,setRetry]=useState(0);
  const cache=useRef<ReadCache<Queue>>({});
  useEffect(()=>{
    const controller=new AbortController();
    const stop=pollWhileVisible(async()=>{
        try{
          const current=await api<Queue>(`/library/guests?feed=${encodeURIComponent(feed)}&offset=${offset}`,
            {signal:AbortSignal.any([controller.signal,AbortSignal.timeout(15000)])},cache.current);
          if(!controller.signal.aborted){setValue(current);setError("");}
        }catch(error){if(!controller.signal.aborted)setError(errorText(error));}
      },5000);
    return()=>{stop();controller.abort();};
  },[feed,offset,retry]);
  return <section className="panel" aria-label="Guests to name">
    <div className="section-heading"><h2>Name guests {value&&<small>{value.total}</small>}</h2></div>
    {error&&<p className="error" role="alert">{error} <button className="quiet"
      onClick={()=>setRetry(retry+1)}>Retry</button></p>}
    {!value&&!error&&<p role="status">Finding guests to name...</p>}
    {value&&!value.items.length&&<p>{value.total?"No guests on this page.":"No guests need a name or photo."}</p>}
    {value?.items.map(item=><article className="voice-map" key={item.job_id}>
      <h3>{item.name||"Guest to name"}</h3>
      <p>{item.title} · {time(item.total_us)} speaking</p>
      <button onClick={()=>onOpen(item.job_id)}>Name guest</button>
    </article>)}
    {!!value&&(offset>0||value.has_more)&&<div className="toolbar">
      <button className="quiet" disabled={!offset} onClick={()=>setOffset(Math.max(0,offset-50))}>Previous</button>
      <button className="quiet" disabled={!value.has_more} onClick={()=>setOffset(offset+50)}>Next</button>
    </div>}
  </section>;
}
