export interface Cue {
  id: string; start_us: number; end_us: number; text: string;
  speaker: string; confirmed: boolean; warning: string;
  speaker_id?: string; speaker_override?: boolean; speaker_warning?: string;
}
export interface Crop {x:number;y:number;zoom:number}
export interface Speaker {
  id:string;label:string;name:string;confirmed:boolean;portrait?:string;portrait_confirmed?:boolean;crop?:Crop;
  not_main?:boolean;
  same_voice_as?:string;
  person_id?:string;
}
export const hasConfirmedPhoto=(speaker?:Speaker)=>!!(speaker?.name && speaker.confirmed &&
  speaker.portrait && speaker.portrait_confirmed);
export interface SpeakerTurn { id: string; start_us: number; end_us: number; speaker_id: string; confirmed?:boolean }
export interface Visual {
  preset:"classic"|"studio_ring"|"margin_notes";background:string;accent:string;
  caption_size:"standard"|"large";effect:"soft_rim"|"outline";waveform:boolean;featured:string[];
}
export const classicVisual:Visual={preset:"classic",background:"#101d27",accent:"#83e6c2",
  caption_size:"standard",effect:"soft_rim",waveform:true,featured:[]};
export interface SpeakerSummary extends Speaker {
  total_us: number; turn_count: number;
  main_eligible?:boolean;
  samples: {turn_id: string; start_us: number; end_us: number; overlap: boolean}[];
}
export interface Clip {
  id: string; start_us: number; end_us: number; title: string;
  selected: boolean; rejected: boolean; provenance: string; rationale: string;
}
export interface Brand { show: string; accent: string; logo: string }
export interface Person {id:string;name:string;portrait:string;rights_confirmed:boolean;recurring_host?:boolean}
export interface ShowProfile {feed:string;revision:number;rights_confirmed:boolean;brand:Brand|null;visual:Visual|null;people:Person[];voice_matching_enabled?:boolean;auto_reuse_hosts_enabled?:boolean;transcription_words?:string[];transcription_words_revision?:number}
export interface VoiceMatching {
  enabled:boolean; model:string;cached_groups:number;
  comparison?:{eligible_groups:number;references_ready:boolean;group_limit:number;task_id:string|null;
    status:"disabled"|"queued"|"running"|"setup_required"|"eligible"|"complete"};
  references:{id:string;person_id:string;title:string;speaker_label:string;seconds:number;usable:boolean}[];
  suggestions:{person_id:string;speaker_id:string;name:string;similarity:number;margin:number;recurring_host:boolean}[];
  auto_reuse_hosts_enabled?:boolean;
  mapped_groups?:{speaker_id:string;person_id:string;reason:string;similarity?:number}[];
  likely_guest_id?:string;
  defaults?:{speaker_id:string;kind:string;reason:string}[];
}
export interface Episode {
  feed: string; guid: string; title: string; show: string; description: string;
  date: string; url: string; artwork?:string; episode_number?:number|null;
  publication_date?:string|null; episode_header?:string; metadata_notice?:string;
  episode_number_source?:"local"|"publisher"|null; local_episode_number?:number|null;
  enclosures: {url: string; type: string; length: string}[];
}
export interface Numbering {revision:number;offset:number;example_base:number}
export interface Feed { show: string; language: string; artwork: string; episodes: Episode[]; numbering?:Numbering }
export interface Task {
  id: string; kind: string; status: string; progress: number; message: string; cancel: number;
}
export interface EpisodeState {
  category:"needs_you"|"working"|"review"|"done";stage:string;message:string;next_action:string;
  progress_percent:number|null;eta_seconds:number|null;queue_position:number|null;
}
export interface Artifact {
  id: string; key: string; decision: string; note: string; stale: boolean; sample: boolean;
  snapshot: {title: string; output_id: string; start_us: number; end_us: number};
  photo_credit_text?:string;
}
export type AudioMode = "original"|"light";
export interface CameraPositionState {
  state:"unavailable"|"unmeasured"|"review"|"ready";revision:number;source_key?:string;
  origin?:"unconfirmed"|"manual"|"automatic";reason?:string;tracking_pending?:boolean;
  confirmed_samples?:number;people?:Record<string,string>;
  tracks?:{id:string;rect:number[]}[];assignments?:Record<string,string>;suggestions?:Record<string,string>;
  frame?:{name:string;width:number;height:number;time_us:number};
}
export interface Job {
  camera_positions?:CameraPositionState;
  state?:EpisodeState;
  id: string; title: string; revision: number; transcript_revision: number;
  language: string; stage: string; source: string; source_hash?:string; duration_us: number;
  local_audio?:{name:string}|null;source_issue?:string|null;
  cues: Cue[]; clips: Clip[]; brand: Brand; episode: Episode; tasks?: Task[]; artifacts?: Artifact[];
  speakers?: Speaker[]; speaker_turns?: SpeakerTurn[]; speaker_summaries?: SpeakerSummary[];
  visual?:Visual;
  show_branding?:"show"|"episode";
  icon_mode?:"auto"|"custom"|"none";
  icon_notice?:string;
  show_profile?:ShowProfile;
  voice_undo?:string[];
  voice_matching?:VoiceMatching;
  guest_name_suggestion?:string;
  preview_key?:string|null;
  speaker_readiness?:{ready:boolean;unresolved:{speaker_id:string;label:string;total_us:number;reason:string}[];
    reasons:string[];substantial_us:number;threshold_reason:string;
    unclustered_passages?:{start_us:number;end_us:number}[]};
  unclustered_decisions?:{speaker_id:string;start_us:number;end_us:number}[];
  voice_passages?:{policy:string;context:string;items:{id:string;start_us:number;end_us:number;kind:string;
    reason:string;parts:{start_us:number;end_us:number;speaker_id:string}[]}[]};
  transcript_corrections?:{id:string;cue_id:string;before:string;after:string;status:"applied"|"reverted"|"edited";
    edits:{before:string;after:string;source:string}[]}[];
  transcript_refresh?:{status:string;proofreading?:{status:string;message?:string}};
  library_item?:{id:string;status:string;message:string;origin:string}|null;
  numbering?:Numbering;
  workflow?:{phase:string;auto_preview:boolean;preview_error?:string;preview_key?:string;preview_pending?:boolean};
  audio_mode?:"inherit"|AudioMode;
  audio_settings:{show_key:string;show_revision:number;show_mode:AudioMode;
    episode_mode:"inherit"|AudioMode;effective_mode:AudioMode};
}
export interface Status {
  model_ready: boolean; speaker_model_ready: boolean; speaker_model_error: string;
  error: string; free_gib: number|null; free_bytes?:number|null; tools: Record<string,string>;
  storage?:{state:"complete"|"partial"|"unavailable";bytes:number|null;files:number;excluded_links:number;
    errors:number;limited:boolean;measured_at:number;cached:boolean;reason?:string};
}
export type JobSummary = Pick<Job,"id"|"title"|"stage"|"duration_us">;

export class ApiError extends Error {
  constructor(message:string,public status:number) {super(message);}
}
export interface ReadCache<T>{path?:string;etag?:string;value?:T}
export async function api<T>(path: string, options: RequestInit = {}, cache?:ReadCache<T>): Promise<T> {
  const signal=options.signal ?? ((!options.method || options.method==="GET")?AbortSignal.timeout(15000):undefined);
  if(cache&&cache.path!==path){cache.path=path;cache.etag=undefined;cache.value=undefined;}
  const headers=new Headers(options.headers);
  if(!(options.body instanceof FormData)&&!headers.has("Content-Type"))headers.set("Content-Type","application/json");
  if(cache?.etag&&cache.value!==undefined)headers.set("If-None-Match",cache.etag);
  try {
    const response = await fetch(`/api${path}`, {
      ...options,signal,headers,
    });
    if(response.status===304){
      if(cache?.path===path&&cache.value!==undefined)return cache.value;
      throw new ApiError("The saved response is no longer available. Reload this view.",304);
    }
    const data = await response.json();
    if (!response.ok) {
      const detail = data.detail;
      throw new ApiError(typeof detail === "string" ? detail : JSON.stringify(detail),response.status);
    }
    if(cache?.path===path&&!signal?.aborted){
      cache.etag=response.headers.get("ETag")||undefined;cache.value=data as T;
    }
    return data as T;
  } catch(error) {
    if(signal?.reason?.name==="TimeoutError")
      throw new Error("The local application did not respond within 15 seconds. Retry, or check that the launcher is still running.");
    throw error;
  }
}

export const post = <T,>(path: string, value: unknown = {}) =>
  api<T>(path, {method: "POST", body: JSON.stringify(value)});
export const seconds = (us: number) => Math.round(us / 1000) / 1000;
export const diskSize = (bytes:number|null|undefined) => {
  if(typeof bytes!=="number"||!Number.isFinite(bytes)||bytes<0)return "unavailable";
  if(bytes===0)return "0 B";
  const units=["B","KiB","MiB","GiB","TiB","PiB"];
  const unit=Math.min(units.length-1,Math.max(0,Math.floor(Math.log(bytes)/Math.log(1024))));
  return `${(bytes/1024**unit).toLocaleString(undefined,{maximumFractionDigits:unit?2:0})} ${units[unit]}`;
};
export const time = (us: number) => {
  const s = Math.floor(us / 1e6);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
};
export const newId = () => crypto.randomUUID().replaceAll("-", "");
export const withSourceVersion=(path:string,hash?:string)=>
  hash?`${path}${path.includes("?")?"&":"?"}version=${encodeURIComponent(hash)}`:path;
