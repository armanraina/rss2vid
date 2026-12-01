import {Numbering} from "./types";

export type LibraryStatus="new"|"preparing"|"held"|"review"|"ready"|"uploading"|"uploaded"|"failed";
export type EpisodeOutput="episode"|"reels"|"camera";
export type Channel={id:string;title:string};
export type Destination={revision:number;channel_id:string;channel_title:string};
export type LibraryEpisode={identity:string;feed:string;job_id:string|null;title:string;date:string|null;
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
  held:"Resolve voices",review:"Review video",ready:"Open approved video",uploading:"View transfer",
  uploaded:"View episode",failed:"Review episode issue"};
export const errorText=(error:unknown)=>error instanceof Error?error.message:String(error);
