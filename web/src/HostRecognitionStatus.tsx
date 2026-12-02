import {useEffect,useState} from "react";
import {api,Job,post} from "./types";
import {errorText} from "./libraryTypes";
import {HostSetup,canLearn,recognitionOn} from "./hostRecognition";
import {pollWhileVisible} from "./visiblePolling";

export default function HostRecognitionStatus({job,disabled,action,receive}:{
  job:Job;disabled:boolean;action:(work:()=>Promise<void>)=>Promise<void>;receive:(job:Job)=>void;
}) {
  const [setup,setSetup]=useState<HostSetup>(),[error,setError]=useState("");
  useEffect(()=>{
    let active=true;
    async function read(){try{
      const current=await api<HostSetup>(`/shows/hosts/setup?feed=${encodeURIComponent(job.episode.feed)}`);
      if(active){setSetup(current);setError("");}
    }catch(error){if(active)setError(errorText(error));}}
    const stop=pollWhileVisible(read,4000);
    return()=>{active=false;stop();};
  },[job.episode.feed]);
  if(error)return <p role="status">Host recognition status unavailable: {error}</p>;
  if(!setup||!setup.hosts.length)return null;
  const comparison=job.voice_matching?.comparison;
  const automatic=(comparison as typeof comparison&{automatic_followup?:{state:string}})?.automatic_followup;
  const automaticPending=!!automatic&&["pending","queued","running"].includes(automatic.state);
  const preparing=setup.hosts.some(host=>host.status==="initializing"||host.initialization?.status==="running");
  const canCompare=!!comparison&&comparison.eligible_groups>0&&["eligible","setup_required"].includes(comparison.status)&&
    setup.hosts.some(host=>host.usable_reference_count>0||canLearn(host));
  return <section aria-label="Automatic host recognition" className="panel">
    {!recognitionOn(setup)?<p>Host recognition is off. Enable “Recognize hosts automatically” once in People to allow short local voice fingerprints.</p>:
      preparing?<p role="status">Preparing known host voices for this podcast. No sample selection is needed.</p>:
      automaticPending?<p role="status">Matching known hosts automatically. No Listen or confirmation step is needed for strong, unique matches.</p>:
      automatic?.state==="blocked"?<p role="status">Original audio needs repair before automatic host matching.</p>:
      automatic&&["failed","cancelled","interrupted"].includes(automatic.state)?
        <p role="status">Automatic host matching stopped. Your speaker decisions are unchanged; retry when the local issue is resolved.</p>:
      setup.setup_complete?<><p role="status">Known host voices are ready. Strong, unique matches receive their name and photo automatically.</p>
        {comparison?.status==="complete"&&<p className="muted">Only uncertain or unknown voices need manual review.</p>}
      </>:<><p role="status">{setup.hosts.some(host=>host.initialization?.status==="error")?
        "Local host recognition needs attention. Details are in People → Edit → Voice details.":
        setup.hosts.some(canLearn)?
        "Host voices can be learned from already identified speech. No clips need to be supplied.":
        "Waiting for confirmed host speech. Names and photos alone never identify a voice."}</p>
      </>}
    {recognitionOn(setup)&&!preparing&&!automaticPending&&automatic?.state!=="blocked"&&canCompare&&<button className="quiet" disabled={disabled}
      onClick={()=>void action(async()=>{
        const current=await api<Job>(`/jobs/${job.id}?editor=true`);
        await post(`/jobs/${job.id}/hosts/compare`,{revision:current.revision});
        receive(await api<Job>(`/jobs/${job.id}?editor=true`));
      })}>{automatic&&["failed","cancelled","interrupted"].includes(automatic.state)?"Retry host matching":"Match known hosts"}</button>}
  </section>;
}
