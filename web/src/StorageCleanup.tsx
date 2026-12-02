import {useState} from "react";
import {api,diskSize,post} from "./types";
import {errorText} from "./libraryTypes";

type Result={state:"complete"|"pending_purge"|"interrupted";message:string;freed_bytes:number;archived:string[]};
type Pending=Result&{id:string;selected:string[]};
type Review={id:string;expires:number;items:{id:string;kind:string;path:string;episode:string;bytes:number}[];
  skipped:Record<string,number>;pending:Pending[]};

export default function StorageCleanup(){
  const [review,setReview]=useState<Review>(),[selected,setSelected]=useState<string[]>([]);
  const [confirmed,setConfirmed]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const [last,setLast]=useState<Pending>();
  async function inspect(){
    setBusy(true);setError("");setConfirmed(false);setSelected([]);
    try{setReview(await api<Review>("/cleanup"));setLast(undefined);}
    catch(error){setError(errorText(error));}finally{setBusy(false);}
  }
  async function clean(id:string,items:string[]){
    setBusy(true);setError("");
    try{
      const result=await post<Result>(`/cleanup/${id}`,{selected:items,confirmed});
      setLast({...result,id,selected:items});setReview(undefined);setSelected([]);setConfirmed(false);
    }catch(error){setError(errorText(error));}finally{setBusy(false);}
  }
  return <section aria-label="Storage cleanup">
    <p>Review old drafts and temporary files before removing them. Original recordings, reviewed videos and edit history are kept.</p>
    <button className="quiet" disabled={busy} onClick={()=>void inspect()}>{busy?"Checking cleanup...":"Review cleanup"}</button>
    {error&&<p role="alert" className="error">{error}</p>}
    {last&&<p role="status" className={last.state==="complete"?"success":"warning"}>{last.message}
      {last.state==="complete"&&` Removed ${diskSize(last.freed_bytes)} of derived files.`}
      {!!last.archived?.length&&` Archived ${last.archived.length} experiment folders outside Studio data.`}</p>}
    {(last?.state==="pending_purge"?[last]:review?.pending||[]).map(item=><div key={item.id}>
      <p className="warning">{item.message}</p>
      <button disabled={busy||!confirmed} onClick={()=>void clean(item.id,item.selected)}>
        {item.state==="interrupted"?"Recover interrupted cleanup":"Finish confirmed cleanup"}</button>
    </div>)}
    {!!review&&!review.items.length&&<p>No eligible old drafts or temporary files.</p>}
    {!!review&&review.items.length>0&&<div>
      {review.items.map(item=><label className="check" key={item.id}>
        <input type="checkbox" checked={selected.includes(item.id)} disabled={busy}
          onChange={event=>{setConfirmed(false);setSelected(event.target.checked?[...selected,item.id]:selected.filter(id=>id!==item.id));}}/>
        <span><strong>{item.kind==="experiment"?"Archive experiment":item.kind==="draft"?"Delete superseded draft":"Delete temporary file"}</strong>
          {` · ${diskSize(item.bytes)}`}<br/>{item.episode&&<>{item.episode}<br/></>}
          <small>{item.path}</small></span>
      </label>)}
      <p>{review.items.filter(item=>selected.includes(item.id)&&item.kind!=="experiment")
        .reduce((sum,item)=>sum+item.bytes,0)>0?`Selected derived files: ${diskSize(review.items
          .filter(item=>selected.includes(item.id)&&item.kind!=="experiment").reduce((sum,item)=>sum+item.bytes,0))}. `:""}
        Experiments are moved to a sibling archive, not deleted or counted as freed space.</p>
      <button disabled={busy||!confirmed||!selected.length} onClick={()=>void clean(review.id,selected)}>Clean selected items</button>
    </div>}
    {(!!review?.items.length||!!review?.pending.length||last?.state==="pending_purge")&&
      <label className="check"><input type="checkbox" checked={confirmed} disabled={busy}
        onChange={event=>setConfirmed(event.target.checked)}/>I reviewed the selected cleanup and confirm it.</label>}
    {!!review&&Object.keys(review.skipped).length>0&&<details><summary>Protected or skipped items</summary>
      {Object.entries(review.skipped).map(([reason,count])=><p key={reason}>{reason} ({count})</p>)}</details>}
  </section>;
}
