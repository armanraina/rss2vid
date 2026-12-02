import {EpisodeState,Job,Numbering} from "./types";

export type LibraryStatus="new"|"preparing"|"held"|"review"|"ready"|"uploading"|"uploaded"|"failed";
export type EpisodeOutput="episode"|"reels"|"camera";
export type Channel={id:string;title:string};
export type Destination={revision:number;channel_id:string;channel_title:string};
export type LibraryEpisode={identity:string;feed:string;job_id:string|null;title:string;date:string|null;
  state?:EpisodeState;
  episode_number:number|null;episode_header:string;number_source:string|null;status:LibraryStatus;
  duration_us:number;message:string;item_id:string|null;artifact_id:string|null;progress?:number;version_check_required?:boolean;
  failure_kind?:"source"|"transfer"|"preparation";continue_preparation?:boolean;
  retryable?:boolean;releasable?:boolean;
  enclosures:{url:string;type:string;length:string}[]};
export type ShowArtwork={has_artwork:boolean;artwork_key:string;artwork_notice:string};
export type Library={shows:({feed:string;title:string;error:string}&ShowArtwork)[];
  episodes:LibraryEpisode[];counts:Partial<Record<LibraryStatus,number>>};
export type ProductionValue=string|boolean;
export type Production={revision:number;values:Record<string,ProductionValue>;sources:Record<string,string>;
  overrides:Record<string,ProductionValue>;numbering?:Numbering;destination?:Destination|null};
export const statusLabel:Record<LibraryStatus,string>={new:"Not prepared",preparing:"Preparing locally",
  held:"Needs attention",review:"Ready to review",ready:"Approved",uploading:"Transferring to YouTube",
  uploaded:"Uploaded",failed:"Needs attention"};
export const nextAction:Record<LibraryStatus,string>={new:"Prepare",preparing:"Open progress",
  held:"Resolve voices",review:"Open review",ready:"Open approved video",uploading:"View transfer",
  uploaded:"View episode",failed:"Review episode issue"};
export const errorText=(error:unknown)=>error instanceof Error?error.message:String(error);
export const episodeCategory=(row:LibraryEpisode):EpisodeState["category"]=>row.state?.category||
  (["preparing","uploading"].includes(row.status)?"working":row.status==="uploaded"?"done":
    row.status==="review"?"review":"needs_you");
export function progressDetail(state:EpisodeState){
  const estimate=state.eta_seconds;
  const time=estimate===null?"Estimating time":estimate<60?"Less than a minute left":
    estimate<3600?`About ${Math.round(estimate/60)} min left`:`About ${Math.round(estimate/360)/10} h left`;
  return [state.progress_percent!==null?`${state.progress_percent}%`:"",
    state.queue_position!==null?`Queue #${state.queue_position}`:"",
    state.category==="working"&&state.progress_percent!==null?time:""].filter(Boolean).join(" · ");
}
export function taskState(job:Job):EpisodeState|undefined{
  const task=job.tasks?.find(task=>["queued","running"].includes(task.status));
  if(!task)return;
  if(job.state?.category==="working")return job.state;
  return {category:"working",stage:task.status==="queued"?"Queued":"Preparing episode",
    next_action:"Open progress",message:task.message,
    progress_percent:task.status==="queued"?null:Math.round(task.progress*100),
    eta_seconds:null,queue_position:null};
}
