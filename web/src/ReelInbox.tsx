import {useEffect,useId,useState} from "react";
import {api,seconds} from "./types";

interface ReelSummary {
  job_id:string;job_title:string;clip_id:string;hook:string;duration_us:number;status:string;busy:boolean;
}
interface Inbox {items:ReelSummary[];offset:number;next_offset:number|null;method:string}
export interface ReelInboxProps {onOpen:(jobId:string,clipId?:string)=>void}

export default function ReelInbox({onOpen}:ReelInboxProps) {
  const heading=useId(), [data,setData]=useState<Inbox|null>(null);
  const [offset,setOffset]=useState(0), [version,setVersion]=useState(0), [error,setError]=useState("");
  useEffect(()=>{
    const controller=new AbortController();setError("");setData(null);
    void api<Inbox>(`/reels?limit=30&offset=${offset}`,{signal:controller.signal})
      .then(setData).catch(reason=>{
        if(!controller.signal.aborted)setError(reason instanceof Error?reason.message:String(reason));
      });
    return ()=>controller.abort();
  },[offset,version]);
  return <section className="reel-inbox" aria-labelledby={heading}>
    <header><h2 id={heading}>Reels to review</h2>
      <p>Across your local episode library. Instagram is local export only.</p>
      <button type="button" onClick={()=>setVersion(value=>value+1)}>Refresh reels</button>
    </header>
    {error?<p role="alert">{error}</p>:!data?<p role="status">Loading reels…</p>:<>
      {!data.items.length?<p>No reels need selection or review. Prepare an episode or pick from its script.</p>:
        <ul className="reel-list">{data.items.map(item=><li key={`${item.job_id}-${item.clip_id}`}>
          <button type="button" onClick={()=>onOpen(item.job_id,item.clip_id)}>{item.hook}</button>
          <p>{item.job_title} · {seconds(item.duration_us)} seconds · {item.status}
            {item.busy?" · episode busy":""}</p>
          <p>Episode ID: <code>{item.job_id}</code></p>
        </li>)}</ul>}
      <nav aria-label="Reels pages">
        <button type="button" disabled={offset===0} onClick={()=>setOffset(Math.max(0,offset-30))}>Previous</button>
        <button type="button" disabled={data.next_offset===null}
          onClick={()=>{if(data.next_offset!==null)setOffset(data.next_offset);}}>Next</button>
      </nav>
    </>}
  </section>;
}
