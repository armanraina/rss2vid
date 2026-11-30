import {useEffect,useRef,useState} from "react";
import {api} from "./types";

interface Palette {colors:string[];image:string;message:string}
interface Props {jobId:string;background:string;accent:string;disabled:boolean;choose:(color:string)=>void}

function luminance(color:string) {
  return [1,3,5].map(index=>parseInt(color.slice(index,index+2),16)/255)
    .map(value=>value<=.04045?value/12.92:((value+.055)/1.055)**2.4)
    .reduce((sum,value,index)=>sum+value*[.2126,.7152,.0722][index],0);
}
function contrast(first:string,second:string) {
  const a=luminance(first),b=luminance(second);
  return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
}

export default function CoverColors({jobId,background,accent,disabled,choose}:Props) {
  const [palette,setPalette]=useState<Palette>();
  const [loading,setLoading]=useState(false);
  const [error,setError]=useState("");
  const request=useRef<AbortController|undefined>(undefined);
  useEffect(()=>{
    const controller=new AbortController();request.current=controller;
    setPalette(undefined);setError("");setLoading(true);
    api<Palette>(`/jobs/${jobId}/cover-colors`,{signal:controller.signal})
      .then(value=>{if(!controller.signal.aborted)setPalette(value);})
      .catch(reason=>{if(!controller.signal.aborted)setError(String(reason));})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return ()=>request.current?.abort();
  },[jobId]);
  async function suggest() {
    request.current?.abort();
    const controller=new AbortController();request.current=controller;
    setLoading(true);setError("");
    try {
      const value=await api<Palette>(`/jobs/${jobId}/cover-colors`,
        {method:"POST",body:"{}",signal:controller.signal});
      if(!controller.signal.aborted)setPalette(value);
    } catch(reason) {if(!controller.signal.aborted)setError(String(reason));}
    finally {if(!controller.signal.aborted)setLoading(false);}
  }
  return <div className="cover-colors">
    <button className="quiet" disabled={disabled||loading} onClick={()=>void suggest()}>Suggest cover colors</button>
    {loading && <small role="status">Reading cover colors; your manual accent stays available.</small>}
    {error && <p role="alert" className="warning">{error}</p>}
    {palette?.colors.length ? <>
      <div className="cover-palette">
        <img src={palette.image} alt="Podcast cover used for color suggestions" />
        <div><strong>Cover colors</strong><div className="cover-swatches">
          {palette.colors.map(color=>{
            const ratio=contrast(color,background),usable=ratio>=4.5;
            const explanation=`${ratio.toFixed(2)}:1 contrast${usable?"":" / below 4.5:1 on this background"}`;
            return <button key={color} className="quiet cover-swatch" aria-label={`Use cover color ${color}`}
              aria-pressed={accent.toLowerCase()===color} disabled={disabled||!usable} title={explanation}
              onClick={()=>choose(color)}>
              <span style={{backgroundColor:color}} aria-hidden="true" />
              <code>{color}</code><small>{explanation}</small>
            </button>;
          })}
        </div></div>
      </div>
      <small>One click sets the shared video accent. Background, captions and photos stay unchanged.</small>
    </>:palette && <small>{palette.message}</small>}
  </div>;
}
