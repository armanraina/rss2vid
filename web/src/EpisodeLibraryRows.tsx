import {useRef,useState} from "react";
import {LibraryEpisode,nextAction,progressDetail,statusLabel} from "./libraryTypes";
import {time} from "./types";

type Props={rows:LibraryEpisode[];selecting:boolean;selected:string[];busy:boolean;
  onSelect:(identity:string,checked:boolean)=>void;onOpen:(row:LibraryEpisode)=>void;
  onRecover:(row:LibraryEpisode)=>void;onAudio:(row:LibraryEpisode)=>void};

function EpisodeRow({row,selecting,selected,busy,onSelect,onOpen,onRecover,onAudio}:Omit<Props,"rows">&{row:LibraryEpisode}){
  const [details,setDetails]=useState(false),more=useRef<HTMLButtonElement>(null);
  const detailsId=`episode-details-${row.identity}`;
  function close(){setDetails(false);more.current?.focus();}
  return <article className={`library-row${selecting?" is-selecting":""}`} data-status={row.status}
    data-category={row.state?.category}
    onKeyDown={event=>{if(details&&event.key==="Escape"){event.stopPropagation();close();}}}>
    {selecting&&<input type="checkbox" aria-label={`Select ${row.title}`} checked={selected.includes(row.identity)}
      disabled={busy} onChange={event=>onSelect(row.identity,event.target.checked)}/>}
    <div className="row-title"><h3>{row.title}</h3>
      <p className="row-meta">{row.episode_header||"Publication date unavailable"}{row.duration_us>0?` · ${time(row.duration_us)}`:""}</p>
      {row.state&&<p className="row-state"><strong>{row.state.stage}</strong>
        {progressDetail(row.state)&&` · ${progressDetail(row.state)}`}
        {row.state.category!=="working"&&row.state.message!==row.state.stage&&` · ${row.state.message}`}</p>}</div>
    <button className="quiet row-primary" disabled={busy} onClick={()=>onOpen(row)}>
      {row.state?.next_action||(row.status==="held"?"Match voices":row.continue_preparation?"Continue preparation":
        row.status==="failed"?({source:"Repair episode audio",transfer:"Review transfer issue",
          preparation:"Review preparation error"}[row.failure_kind||"preparation"]):
        nextAction[row.status])}</button>
    <button className="quiet row-more" ref={more} aria-label={`Details and actions for ${row.title}`}
      aria-expanded={details} aria-controls={detailsId} onClick={()=>setDetails(!details)}>
      <svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor">
        <circle cx="5" cy="12" r="1.7"/><circle cx="12" cy="12" r="1.7"/><circle cx="19" cy="12" r="1.7"/>
      </svg></button>
    {details&&<section className="row-details" id={detailsId} aria-label={`Details and actions for ${row.title}`}>
      <div className="row-details-heading"><strong>{row.state?.stage||statusLabel[row.status]}</strong>
        <button className="quiet" onClick={close}>Close episode details</button></div>
      {(row.state?.message||row.message)&&<p>{row.state?.message||row.message}</p>}
      <button className="quiet" disabled={busy} onClick={()=>onAudio(row)}>Audio source…</button>
      {!!row.item_id&&(row.status==="held"&&row.releasable||row.status==="failed"&&row.retryable)&&<button className="quiet" disabled={busy}
        onClick={()=>onRecover(row)}>{row.status==="held"?"Recheck resolved episode":"Retry preparation"}</button>}
      {row.number_source&&<details className="row-numbering"><summary>Episode numbering</summary>
        <p>{row.episode_number!==null?`Episode ${row.episode_number}. `:""}
          {row.number_source==="local"?"Assigned from the saved catalog order.":`Number source: ${row.number_source}.`}
          {" "}Numbering can be reviewed in podcast Settings.</p></details>}
    </section>}
  </article>;
}

export default function EpisodeLibraryRows({rows,...props}:Props){
  return <>{rows.map(row=><EpisodeRow key={`${row.feed}:${row.identity}`} row={row} {...props}/>)}</>;
}
