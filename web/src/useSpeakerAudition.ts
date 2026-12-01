import {useEffect,useRef,useState} from "react";
import {withSourceVersion} from "./types";

interface Audition {
  key:string;group:string;phase:"loading"|"playing"|"ended"|"error";error:string;showLoading:boolean;
}

export function useSpeakerAudition(sourceHash:string|undefined) {
  const audio=useRef<HTMLAudioElement>(null);
  const generation=useRef(0);
  const timer=useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [state,setState]=useState<Audition>();
  const clearTimer=()=>{if(timer.current!==undefined)clearTimeout(timer.current);};
  function stop() {
    generation.current++;clearTimer();
    if(audio.current){
      audio.current.onplaying=null;audio.current.onended=null;audio.current.onerror=null;
      audio.current.pause();audio.current.removeAttribute("src");audio.current.load();
    }
    setState(undefined);
  }
  useEffect(()=>{
    const player=audio.current;setState(undefined);
    return ()=>{
      generation.current++;clearTimer();
      if(player){player.onplaying=null;player.onended=null;player.onerror=null;player.pause();player.removeAttribute("src");player.load();}
    };
  },[sourceHash]);
  function play(job:string,group:string,key:string,start:number,end:number) {
    const player=audio.current;
    if(!player){
      setState({key,group,phase:"error",error:"Audio player unavailable. Reload Studio and retry.",showLoading:false});
      return;
    }
    const token=++generation.current;
    clearTimer();player.pause();
    const url=new URL(withSourceVersion(`/api/jobs/${job}/audition?start_us=${start}&end_us=${end}`,sourceHash),location.origin).href;
    setState({key,group,phase:"loading",error:"",showLoading:false});
    timer.current=setTimeout(()=>{if(token===generation.current)setState(previous=>
      previous?{...previous,showLoading:true}:previous);},150);
    function phase(value:Audition["phase"],error="") {
      if(token!==generation.current)return;
      clearTimer();setState({key,group,phase:value,error,showLoading:false});
    }
    player.onplaying=()=>{if(player.currentSrc===url)phase("playing");};
    player.onended=()=>phase("ended");
    player.onerror=()=>{
      phase("error","Could not play this local excerpt. Retry, or check the source audio.");
      void fetch(url).then(async response=>{
        if(!response.ok){
          const data:unknown=await response.json();
          if(typeof data==="object"&&data!==null&&"detail" in data&&typeof data.detail==="string")
            phase("error",data.detail);
        }
      }).catch(error=>{
        if(token===generation.current)phase("error",`Cannot reach the local audio server: ${String(error)}`);
      });
    };
    player.src=url;
    void player.play().catch(error=>{
      if(token!==generation.current)return;
      phase("error",error instanceof DOMException&&error.name==="NotAllowedError"?
        "Your browser blocked audio. Allow sound for this local site, then retry the sample.":
        `Cannot play this excerpt. Retry or check the source audio. ${String(error)}`);
    });
  }
  return {audio,state,play,stop};
}
