import {lazy,Suspense,useEffect,useRef,useState} from "react";
import {api,diskSize,post,ReadCache,ShowProfile,Status} from "./types";
import {pollWhileVisible} from "./visiblePolling";
import {Channel,episodeCategory,EpisodeOutput,errorText,Library,LibraryEpisode,Production,ShowArtwork} from "./libraryTypes";
import CameraPicker from "./CameraPicker";
import EpisodeLibraryRows from "./EpisodeLibraryRows";

const EpisodeWorkspace=lazy(()=>import("./EpisodeWorkspace"));
const ProductionSettings=lazy(()=>import("./ProductionSettings"));
const ShowPeople=lazy(()=>import("./ShowPeople"));
const ReelInbox=lazy(()=>import("./ReelInbox"));
const GuestQueue=lazy(()=>import("./GuestQueue"));
const StorageCleanup=lazy(()=>import("./StorageCleanup"));
type PrivateSelection={channel:Channel;count:number;selection_key:string;
  eligible:{job_id:string;artifact_id:string;title:string;version:string}[];
  excluded:{job_id:string;reason:string}[]};

function initialEpisode(){const params=new URLSearchParams(location.hash.slice(1)),id=params.get("episode"),selected=params.get("output");
  const output:EpisodeOutput=selected==="reels"||selected==="camera"?selected:"episode";
  return id&&/^[a-f0-9]{32}$/.test(id)?{id,output,openAudio:output==="episode"&&params.get("adjust")==="audio",
    clip:params.get("clip")||undefined}:null;}

export default function LibraryApp(){
  const [library,setLibrary]=useState<Library>(),[loadError,setLoadError]=useState(""),[status,setStatus]=useState<Status>();
  const [statusError,setStatusError]=useState(""),[feed,setFeed]=useState(""),[tab,setTab]=useState("episodes");
  const [checkingStatus,setCheckingStatus]=useState(false),statusRequest=useRef(0);
  const [cleanupOpen,setCleanupOpen]=useState(false);
  const measuringStorage=useRef(false);
  const [episode,setEpisode]=useState(initialEpisode),[filter,setFilter]=useState("all");
  const [selected,setSelected]=useState<string[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const [selecting,setSelecting]=useState(false);
  const [notice,setNotice]=useState(""),[url,setUrl]=useState(""),[addFeed,setAddFeed]=useState(false);
  const [prepare,setPrepare]=useState(false),[rights,setRights]=useState(false),[models,setModels]=useState(false);
  const [profile,setProfile]=useState<ShowProfile>(),[language,setLanguage]=useState("en");
  const [enclosures,setEnclosures]=useState<Record<string,string>>({});
  const [privateReview,setPrivateReview]=useState<PrivateSelection>(),[audience,setAudience]=useState("");
  const [failedArtwork,setFailedArtwork]=useState(""),[artworkNotice,setArtworkNotice]=useState({feed:"",message:""});
  const [loadingLibrary,setLoadingLibrary]=useState(false),[catalogFeed,setCatalogFeed]=useState<string>();
  const libraryFlight=useRef<{feed:string;controller:AbortController;promise:Promise<Library>}|undefined>(undefined);
  const resolvedArtwork=useRef(new Set<string>());
  const libraryCache=useRef<ReadCache<Library>>({});
  const feedRef=useRef(feed);feedRef.current=feed;
  async function refresh(afterWrite=false):Promise<Library>{
    const current=feedRef.current;
    const previous=libraryFlight.current;
    if(previous?.feed===current){
      // Mutations need one fresh read after an older poll, even if that poll failed.
      return afterWrite?previous.promise.then(()=>refresh(true),()=>refresh(true)):previous.promise;
    }
    previous?.controller.abort();
    if(afterWrite)libraryCache.current.etag=undefined;
    const controller=new AbortController(),timeout=AbortSignal.timeout(60000);
    setLoadingLibrary(true);
    const promise=(async()=>{
      try{
        const value=await api<Library>(`/library${current?`?feed=${encodeURIComponent(current)}`:""}`,
          {signal:AbortSignal.any([controller.signal,timeout])},libraryCache.current);
        if(!controller.signal.aborted&&current===feedRef.current){
          setLibrary(value);setCatalogFeed(current);setLoadError("");
          if(!current&&value.shows[0])setFeed(value.shows[0].feed);
        }
        return value;
      }catch(error){
        const failure=timeout.aborted?new Error("The saved catalog did not finish loading within 60 seconds. Your episodes are unchanged."):error;
        if(!controller.signal.aborted&&current===feedRef.current)setLoadError(errorText(failure));
        throw failure;
      }finally{
        if(libraryFlight.current?.controller===controller){
          libraryFlight.current=undefined;setLoadingLibrary(false);
        }
      }
    })();
    libraryFlight.current={feed:current,controller,promise};
    return promise;
  }
  async function readStatus(storage=false){
    if(measuringStorage.current)return;
    if(storage)measuringStorage.current=true;
    const request=++statusRequest.current;setCheckingStatus(true);
    try{
      const value=await api<Status>(`/status${storage?"?storage=true":""}`);
      if(request===statusRequest.current){
        setStatus(previous=>({...value,storage:value.storage??previous?.storage}));setStatusError("");
      }
    }catch(error){if(request===statusRequest.current)setStatusError(errorText(error));}
    finally{if(storage)measuringStorage.current=false;if(request===statusRequest.current)setCheckingStatus(false);}
  }
  useEffect(()=>{void readStatus();},[]);
  useEffect(()=>{
    if(episode||tab!=="episodes")return;
    const current=feedRef.current;
    const stop=pollWhileVisible(async()=>{try{await refresh();}catch{/* refresh reports failures without clearing the saved catalog. */}},5000);
    return()=>{stop();
      if(libraryFlight.current?.feed===current)libraryFlight.current.controller.abort();};
  },[feed,episode?.id,tab]);
  useEffect(()=>{
    setProfile(undefined);setRights(false);setSelecting(false);clearSelection();
    if(!feed)return;let active=true;
    api<ShowProfile>(`/library/people?feed=${encodeURIComponent(feed)}`).then(value=>{if(active)setProfile(value);})
      .catch(error=>{if(active)setError(errorText(error));});return()=>{active=false;};
  },[feed]);
  const show=library?.shows.find(show=>show.feed===feed);
  useEffect(()=>{
    if(!feed||episode||!show||resolvedArtwork.current.has(feed))return;
    resolvedArtwork.current.add(feed);let active=true;
    void post<ShowArtwork>("/library/artwork/resolve",{url:feed}).then(value=>{
      if(!active)return;
      setLibrary(current=>current?{...current,shows:current.shows.map(show=>show.feed===feed?{...show,...value}:show)}:current);
      setArtworkNotice({feed,message:value.artwork_notice});
    }).catch(error=>{if(active)setArtworkNotice({feed,message:`Podcast icon unavailable: ${errorText(error)}`});});
    return()=>{active=false;};
  },[feed,episode,show?.feed]);
  const artworkKey=`${feed}:${show?.artwork_key||""}`;
  const artworkMessage=artworkNotice.feed===feed?artworkNotice.message:show?.artwork_notice;
  const allRows=library?.episodes.filter(row=>row.feed===feed)||[];
  const catalogReady=!!library&&(catalogFeed===""||catalogFeed===feed);
  const usage=status?.storage,freeBytes=status?.free_bytes!==undefined?status.free_bytes:
    typeof status?.free_gib==="number"?status.free_gib*1024**3:undefined;
  const rows=allRows.filter(row=>filter==="all"||episodeCategory(row)===filter);
  const selection=allRows.filter(row=>selected.includes(row.identity));
  async function action(work:()=>Promise<void>){setBusy(true);setError("");setNotice("");
    try{await work();}catch(error){setError(errorText(error));}finally{setBusy(false);}}
  function open(id:string,output:EpisodeOutput="episode",clip?:string,openAudio=false){
    setEpisode({id,output,clip,openAudio});setPrepare(false);
    history.replaceState(null,"",`${location.pathname}${location.search}#episode=${id}&output=${output}${clip?`&clip=${clip}`:""}${openAudio?"&adjust=audio":""}`);
    window.scrollTo({top:0});
  }
  async function startPreparation(){
    const ids=[...selected];await post("/library/prepare",{feed,identities:ids,language,
      rights_confirmed:!!profile?.rights_confirmed||rights,model_consent:models,enclosures});
    const next=await refresh(true);setSelecting(false);clearSelection();
    if(ids.length===1){const row=next.episodes.find(row=>row.identity===ids[0]);if(row?.job_id)open(row.job_id);}
    else setNotice(`${ids.length} episodes selected for local preparation. Holds affect only the episode that needs attention. Nothing is uploaded.`);
    void readStatus();
  }
  async function reviewPrivate(){
    const settings=await api<Production>(`/library/settings?scope=show&feed=${encodeURIComponent(feed)}`);
    if(!settings.destination?.channel_id)throw new Error("Choose this podcast's verified YouTube destination in Settings first.");
    setPrivateReview(await post("/batch/private/preview",{job_ids:selection.map(row=>row.job_id).filter(Boolean),
      channel_id:settings.destination.channel_id,made_for_kids:audience==="yes"}));
  }
  function rowAction(row:LibraryEpisode){
    if(row.job_id)open(row.job_id);
    else{setSelected([row.identity]);setPrepare(true);setPrivateReview(undefined);}
  }
  function rowAudio(row:LibraryEpisode){
    void action(async()=>{
      const id=row.job_id||(await post<{job_id:string}>("/library/open-episode",{feed:row.feed,identity:row.identity})).job_id;
      open(id,"episode",undefined,true);
    });
  }
  function clearSelection(){setSelected([]);setPrepare(false);setPrivateReview(undefined);setEnclosures({});}
  const counts={needs_you:allRows.filter(row=>episodeCategory(row)==="needs_you").length,
    review:allRows.filter(row=>episodeCategory(row)==="review").length,
    working:allRows.filter(row=>episodeCategory(row)==="working").length,
    done:allRows.filter(row=>episodeCategory(row)==="done").length};
  return <div className="library-studio">
    <header className="topbar"><div className="wordmark"><strong>RSS2Vid <span>Studio</span></strong>
      <small>YOUR PODCAST. READY FOR MORE.</small></div>
      <div className="toolbar"><span className="privacy"><span className="dot"/>Local creation. You control publishing.</span>
        {!episode&&<button className="quiet" aria-pressed={tab==="defaults"} onClick={()=>setTab(tab==="defaults"?"episodes":"defaults")}>App defaults</button>}</div></header>
    <main className="library-main">
      {episode?<Suspense fallback={<p role="status">Opening episode workspace...</p>}><EpisodeWorkspace key={episode.id} id={episode.id} initialOutput={episode.output} clipId={episode.clip}
        rows={allRows} openAudio={episode.openAudio} onFeed={setFeed} onOpenCamera={id=>open(id,"camera")}
        status={status} onBack={()=>{setEpisode(null);history.replaceState(null,"",location.pathname+location.search);void refresh(true).catch(()=>{});}}/>
      </Suspense>:
      <>
        <section className="podcast-hero" aria-label="Saved podcast">
          <div className="podcast-avatar" aria-hidden="true">{show?.has_artwork&&failedArtwork!==artworkKey?
            <img key={artworkKey} src={`/api/library/artwork?feed=${encodeURIComponent(feed)}&v=${encodeURIComponent(show.artwork_key)}`}
              alt="" onError={()=>setFailedArtwork(artworkKey)}/>:
            <svg viewBox="0 0 32 32" fill="none" stroke="currentColor" strokeWidth="2">
              <rect x="11" y="3" width="10" height="17" rx="5"/><path d="M7 14v2a9 9 0 0 0 18 0v-2M16 25v5M11 30h10"/></svg>}</div>
          <div className="podcast-identity"><p className="eyebrow">Podcast library</p>
            <h1>{show?.title||(library?"Your next episode starts here":"Podcast library")}</h1>
            {library?.shows.length?<label className="show-picker">Saved podcast<select aria-label="Saved podcast" value={feed}
              onChange={event=>{setFeed(event.target.value);setTab("episodes");}}>
              {library.shows.map(show=><option key={show.feed} value={show.feed}>{show.title}</option>)}</select></label>:
              <p>{library?"Save an RSS feed once. Prepare, review and publish from one episode list.":
                loadingLibrary?"Loading your saved podcasts...":"Your saved catalog is not loaded."}</p>}
            {feed&&<small className="feed-address">{feed}</small>}
            {(artworkMessage||failedArtwork===artworkKey)&&<small className="muted">
              {artworkMessage||"Podcast icon unavailable. Refresh RSS or check the podcast icon setting."}</small>}</div>
          <div className="hero-actions"><button className="quiet" disabled={busy} onClick={()=>{setAddFeed(!addFeed);setUrl("");}}>
            {addFeed?"Close add podcast":"Add podcast"}</button>
            {feed&&<button className="quiet" disabled={busy} onClick={()=>void action(async()=>{
              const value=await post<{artwork:ShowArtwork}>("/library/feeds",{url:feed});
              setArtworkNotice({feed,message:value.artwork.artwork_notice});setFailedArtwork("");
              await refresh(true);setNotice("Podcast refreshed. Existing numbers, choices and outputs are preserved.");
            })}>Refresh RSS</button>}</div>
        </section>
        {(addFeed||library&&!library.shows.length)&&<form className="panel feed-form" onSubmit={event=>{
          event.preventDefault();void action(async()=>{const value=await post<Library&{selected_feed:string}>("/library/feeds",{url});
            setLibrary(value);setCatalogFeed(value.selected_feed);setFeed(value.selected_feed);
            setAddFeed(false);setTab("episodes");});}}>
          <label>Podcast RSS URL<input required type="url" placeholder="https://example.org/podcast/feed" value={url}
            onChange={event=>setUrl(event.target.value)}/></label>
          <button disabled={busy||!url.trim()}>Save podcast</button>
          <p className="muted">Only the bounded feed catalog is downloaded here, not full recordings.</p>
        </form>}
        {error&&<p role="alert" className="error">{error}</p>}
        {notice&&<p role="status" className="success">{notice}</p>}
        {loadError&&<div className="error" role="alert">{loadError} {library?"Your saved catalog below is unchanged.":"Retry loading your saved catalog; Add podcast is still available."}
          <button className="quiet" disabled={loadingLibrary} onClick={()=>void refresh().catch(()=>{})}>
            {loadingLibrary?"Loading library...":"Retry library"}</button></div>}
        {loadingLibrary&&(!catalogReady||loadError)&&<p role="status">
          {catalogReady?"Updating the saved catalog. Your current list stays available.":"Loading your saved podcast library..."}</p>}
        <nav className="library-tabs" aria-label="Podcast sections">
          {[["episodes","Episodes"],["guests","Name guests"],["reels","Reels to review"],["people","People"],["settings","Settings"]].map(([value,label])=>
            <button key={value} className="quiet" aria-current={tab===value?"page":undefined} disabled={!feed&&value!=="reels"}
              onClick={()=>setTab(value)}>{label}</button>)}
        </nav>
        <Suspense fallback={<p role="status">Opening section...</p>}>
          {tab==="defaults"?<section className="panel"><ProductionSettings feed="" scope="app"/></section>:
          tab==="settings"&&feed?<section className="panel"><ProductionSettings key={feed} feed={feed}
            onChange={async()=>{await refresh(true);}}/></section>:
          tab==="people"&&feed?<ShowPeople key={feed} feed={feed} rows={allRows}/>:
          tab==="guests"&&feed?<GuestQueue key={feed} feed={feed} onOpen={id=>open(id)}/>:
          tab==="reels"?<ReelInbox onOpen={(id,clip)=>open(id,"reels",clip)}/>:<>
            <div className="section-heading library-heading"><h2>Episodes {catalogReady&&<small>{allRows.length}</small>}</h2>
              <button className="quiet" disabled={busy||!allRows.length} aria-pressed={selecting}
                aria-label={selecting?"Done selecting episodes":"Select episodes"}
                onClick={()=>{setSelecting(!selecting);clearSelection();}}>{selecting?"Done":"Select episodes"}</button></div>
            {show&&<CameraPicker key={feed} feed={feed} rows={allRows} disabled={busy} action={action} onAttached={id=>open(id,"camera")}/>}
            <div className="library-filters" aria-label="Filter episodes">
              <label>Show episodes<select aria-label="Show episodes" value={filter} disabled={busy||!catalogReady}
                onChange={event=>{setFilter(event.target.value);clearSelection();}}>
                {[["all",`All episodes (${allRows.length})`],["needs_you",`Needs you (${counts.needs_you})`],
                  ["working",`Working (${counts.working})`],["review",`Ready to review (${counts.review})`],
                  ["done",`Done (${counts.done})`]].map(([value,label])=><option key={value} value={value}>
                    {catalogReady?label:label.replace(/ \(\d+\)$/,"")}</option>)}
              </select></label>
              {selecting&&<div className="selection-tools" aria-label="Episode selection controls">
                <button className="quiet" disabled={busy||!rows.length} onClick={()=>{
                  setSelected(rows.map(row=>row.identity));setPrepare(false);setPrivateReview(undefined);setEnclosures({});
                }}>Select all visible ({rows.length})</button>
                <button className="quiet" disabled={busy||!selected.length} onClick={clearSelection}>Clear selection</button>
              </div>}
            </div>
            {selecting&&!!selected.length&&<section className="selection-bar" aria-label="Selected episodes">
              <strong>{selected.length} selected</strong>
              <button disabled={busy} onClick={()=>{setPrepare(!prepare);setPrivateReview(undefined);}}>
                Prepare {selected.length===1?"episode":`${selected.length} episodes`} locally</button>
              <details><summary>Reviewed full videos → private YouTube</summary>
                <p>No Reels or unreviewed fulls are included. Review the exact eligible list before the native confirmation.</p>
                <label>Are these episodes made for kids?<select value={audience}
                  onChange={event=>{setAudience(event.target.value);setPrivateReview(undefined);}}>
                  <option value="">Choose audience</option><option value="yes">Yes</option><option value="no">No</option>
                </select></label>
                <button className="quiet" disabled={busy||!audience||!selection.some(row=>row.job_id)}
                  onClick={()=>void action(reviewPrivate)}>Review private transfer selection</button>
              </details>
            </section>}
            {prepare&&selected.length>0&&<section className="panel preparation-options"><h3>Prepare selected recordings</h3>
              <p>Transcription, real voice checks, current previews and full videos for review. No transfer authorization.</p>
              {!profile?.rights_confirmed&&<label className="check"><input type="checkbox" checked={rights}
                onChange={event=>setRights(event.target.checked)}/>I have permission to adapt this podcast's recordings and artwork.</label>}
              {(!status?.model_ready||!status?.speaker_model_ready)&&<label className="check"><input type="checkbox" checked={models}
                onChange={event=>setModels(event.target.checked)}/>Allow the one-time public local speech/voice model download (about 550 MB). No audio leaves this computer.</label>}
              {selected.length>1&&(!status?.model_ready||!status?.speaker_model_ready)&&<p className="warning">
                Prepare one episode with model-download consent first, then select a batch.</p>}
              {selection.filter(row=>row.enclosures.length>1).map(row=><label key={row.identity}>Audio for {row.title}
                <select value={enclosures[row.identity]||row.enclosures[0].url}
                  onChange={event=>setEnclosures({...enclosures,[row.identity]:event.target.value})}>
                  {row.enclosures.map(enclosure=><option key={enclosure.url} value={enclosure.url}>
                    {new URL(enclosure.url,location.origin).hostname} / {enclosure.type}</option>)}</select></label>)}
              <details><summary>Recording language</summary><label>Language code<input value={language} maxLength={3}
                onChange={event=>setLanguage(event.target.value)}/></label></details>
              <button disabled={busy||!profile?.rights_confirmed&&!rights||
                (!status?.model_ready||!status?.speaker_model_ready)&&(selected.length>1||!models)}
                onClick={()=>void action(startPreparation)}>Start local preparation</button>
              <button className="quiet" disabled={busy} onClick={()=>{setPrepare(false);if(!selecting)clearSelection();}}>Close preparation</button>
            </section>}
            {privateReview&&<section className="panel private-review"><h3>Review private full-video transfer</h3>
              <p>Destination: <strong>{privateReview.channel.title}</strong> · {privateReview.channel.id}</p>
              <p>{privateReview.count} exact approved full videos. All remain private; this does not authorize Reels.</p>
              <ul>{privateReview.eligible.map(item=><li key={item.job_id}>{item.title} · version <code>{item.version}</code></li>)}</ul>
              {!!privateReview.excluded.length&&<><h4>Not included</h4><ul>{privateReview.excluded.map(item=>
                <li key={item.job_id}>{allRows.find(row=>row.job_id===item.job_id)?.title||item.job_id}: {item.reason}</li>)}</ul></>}
              <button disabled={busy||!privateReview.count} onClick={()=>void action(async()=>{
                const result=await post<{count:number}>("/batch/private/confirm",{job_ids:selection.map(row=>row.job_id).filter(Boolean),
                  channel_id:privateReview.channel.id,made_for_kids:audience==="yes",selection_key:privateReview.selection_key});
                setNotice(`${result.count} reviewed full videos authorized for private transfer to ${privateReview.channel.title}.`);
                setSelecting(false);clearSelection();await refresh(true);
              })}>Confirm {privateReview.count} private transfers to {privateReview.channel.title}</button>
              <button className="quiet" onClick={()=>setPrivateReview(undefined)}>Cancel transfer review</button>
            </section>}
            <section className="episode-library" aria-label="Saved episodes" aria-busy={loadingLibrary}>
              {catalogReady&&!rows.length&&<p className="empty-library">{allRows.length?"No episodes match this filter.":"No saved episodes yet. Add or refresh a podcast above."}</p>}
              <EpisodeLibraryRows rows={catalogReady?rows:[]} selecting={selecting} selected={selected} busy={busy} onOpen={rowAction} onAudio={rowAudio}
                onSelect={(identity,checked)=>{setPrivateReview(undefined);setPrepare(false);setSelected(checked?
                  [...selected,identity]:selected.filter(id=>id!==identity));}}
                onRecover={row=>void action(async()=>{await post(`/batch/${row.item_id}/${row.status==="held"?"release":"retry"}`);
                  await refresh(true);})}/>
            </section>
          </>}
        </Suspense>
        <details className="local-setup" onToggle={event=>{if(event.currentTarget.open)void readStatus(true);}}>
          <summary>Local setup and diagnostics</summary>
          <p className="storage-summary">Studio data: <strong>{usage?diskSize(usage.bytes):checkingStatus?"measuring...":"not measured"}</strong>
            {usage?.state==="partial"?" (partial estimate)":""}{" · "}Drive free: <strong>{diskSize(freeBytes)}</strong></p>
          <p>{status?`Speech model ${status.model_ready?"ready":"not installed"} · voice model ${status.speaker_model_ready?"ready":"not installed"}`:
            "Setup checks are independent of your library."}</p>
          <p>Managed data only: downloaded media, models, imports, videos, cache, database and exports inside Studio's data folder.
            Logical file-size estimate; hard-linked files count once. External recordings, linked folders and installation/runtime files outside that folder are excluded.
            Files being written can change the estimate.</p>
          {usage&&<p>{Number.isFinite(usage.measured_at)?`Measured ${new Date(usage.measured_at*1000).toLocaleString()}. `:""}
            {usage.cached?"Cached measurement. ":""}{usage.excluded_links?`${usage.excluded_links} linked entries excluded. `:""}
            {usage.reason&&<span role="status">{usage.reason}</span>}</p>}
          {(statusError||status?.error||status?.speaker_model_error)&&<p role="alert" className="warning">
            {statusError||status?.error||status?.speaker_model_error}</p>}
          {checkingStatus&&<p role="status">Checking local setup...</p>}
          <button className="quiet" disabled={checkingStatus} onClick={()=>void readStatus(true)}>Check local setup</button>
          <details onToggle={event=>setCleanupOpen(event.currentTarget.open)}>
            <summary>Storage cleanup</summary>
            {cleanupOpen&&<Suspense fallback={<p role="status">Opening cleanup...</p>}><StorageCleanup/></Suspense>}
          </details>
        </details>
      </>}
    </main>
    <footer>Original voices. Local processing. Full episodes and Reels are reviewed independently.</footer>
  </div>;
}
