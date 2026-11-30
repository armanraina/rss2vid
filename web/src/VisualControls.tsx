import {useState} from "react";
import {Job,Visual,classicVisual,post,time} from "./types";
import CoverColors from "./CoverColors";

interface Props {
  job:Job;clock:number;disabled:boolean;change:(value:Partial<Job>)=>void;
  action:(run:()=>Promise<void>)=>Promise<void>;
  flush:()=>Promise<Job|undefined>;
}

export default function VisualControls({job,clock,disabled,change,action,flush}:Props) {
  const visual=job.visual || classicVisual;
  const [previews,setPreviews]=useState<{landscape:string;vertical:string;key:string;at:number}>();
  const key=JSON.stringify({visual,brand:job.brand,revision:job.revision,at:clock});
  const update=(value:Partial<Visual>)=>change({visual:{...visual,...value}});
  function choose(preset:Visual["preset"]) {
    update({preset,background:preset==="margin_notes"?"#f4edd8":"#101d27",
      accent:preset==="margin_notes"?"#b14022":"#83e6c2"});
  }
  return <div className="visual-controls">
    <h3>Choose the whole look</h3>
    <div className="preset-grid">
      <button className="preset" aria-label="Choose Studio Ring" aria-pressed={visual.preset==="studio_ring"}
        disabled={disabled} onClick={()=>choose("studio_ring")}>
        <strong>Studio Ring</strong><span>Stable circles, turn-lit rims, speech-peaked waveform.</span></button>
      <button className="preset" aria-label="Choose Margin Notes" aria-pressed={visual.preset==="margin_notes"}
        disabled={disabled} onClick={()=>choose("margin_notes")}>
        <strong>Margin Notes</strong><span>Square portrait rail, warm paper, more room for words.</span></button>
    </div>
    <button className="quiet" disabled={disabled} aria-pressed={visual.preset==="classic"}
      onClick={()=>choose("classic")}>Classic waveform (existing look)</button>
    {visual.preset!=="classic" && <>
      <p className="muted">Every person with a confirmed local photo in this episode appears automatically.
        Missing photos leave no empty slots or guest labels. With no photos, the composition stays caption-first.
        Unknown and unresolved overlap leave existing portraits unlit.</p>
      <div className="boundary">
        <label>Solid background<input aria-label="Visual background" type="color" value={visual.background}
          disabled={disabled} onChange={e=>update({background:e.target.value})} /></label>
        <div className="accent-control">
          <label>Shared accent<input aria-label="Visual accent" type="color" value={visual.accent}
            disabled={disabled} onChange={e=>update({accent:e.target.value})} /></label>
          <CoverColors key={job.id} jobId={job.id} background={visual.background} accent={visual.accent}
            disabled={disabled} choose={accent=>update({accent})} />
        </div>
        <label>Caption size<select aria-label="Visual caption size" value={visual.caption_size} disabled={disabled}
          onChange={e=>update({caption_size:e.target.value==="large"?"large":"standard"})}>
          <option value="standard">Standard</option><option value="large">Large</option></select></label>
        <label>Speaker outline<select aria-label="Visual rim effect" value={visual.effect} disabled={disabled}
          onChange={e=>update({effect:e.target.value==="outline"?"outline":"soft_rim"})}>
          <option value="soft_rim">Soft rim onset</option><option value="outline">Outline only</option></select></label>
      </div>
      <label className="check"><input type="checkbox" aria-label="Show mixed-track waveform" checked={visual.waveform}
        disabled={disabled} onChange={e=>update({waveform:e.target.checked})} />Show the original mixed-track waveform</label>
      <p className="muted">Photos and crops live in Speakers. Palette contrast below 4.5:1 is refused.
        Caption text stays on two lines; overflow is split using existing subcue timing or reported for correction.</p>
      <button disabled={disabled || !job.duration_us} onClick={()=>void action(async()=>{
        const saved=await flush();if(!saved)return;
        const at=Math.min(Math.max(0,Math.round(clock)),job.duration_us-1);
        const savedVisual=saved.visual || classicVisual;
        const value={revision:saved.revision,visual:savedVisual,brand:saved.brand,at_us:at};
        const [landscape,vertical]=await Promise.all([
          post<{image:string}>(`/jobs/${job.id}/visual-preview`,{...value,format:"landscape"}),
          post<{image:string}>(`/jobs/${job.id}/visual-preview`,{...value,format:"vertical"})]);
        setPreviews({landscape:landscape.image,vertical:vertical.image,
          key:JSON.stringify({visual:savedVisual,brand:saved.brand,revision:saved.revision,at:clock}),at});
      })}>Preview layouts at sample start</button>
      <p className="muted">Latest edits are saved before previewing this moment. No episode audio is
        processed here. Render an encoded sample to check the actual waveform, glow and caption transitions.</p>
      {previews && <div>
        <p className={previews.key===key?"muted":"warning"}>{previews.key===key?
          `Layout preview at ${time(previews.at)} / edits saved automatically.`:
          "Settings changed since this preview. Preview again after saving any portrait/crop changes."}</p>
        <div className="visual-previews"><figure><img src={previews.landscape} alt="Landscape visual preset preview" />
          <figcaption>Landscape / 16:9</figcaption></figure>
          <figure><img src={previews.vertical} alt="Vertical visual preset preview" /><figcaption>Vertical / 9:16</figcaption></figure></div>
      </div>}
    </>}
  </div>;
}
