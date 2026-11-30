import {AudioMode, Job} from "./types";

const label=(mode:AudioMode)=>mode==="light"?"Light noise reduction and leveling":"Original audio";

export default function AudioControls({job,disabled,onChange,onShowDefault}:{
  job:Job;disabled:boolean;onChange:(update:Partial<Job>)=>void;
  onShowDefault:(mode:AudioMode,revision:number)=>void;
}) {
  const settings=job.audio_settings,choice=job.audio_mode || "inherit";
  const effective=choice==="inherit"?settings.show_mode:choice;
  return <section className="panel" aria-labelledby="render-audio-heading">
    <h2 id="render-audio-heading">Render audio</h2>
    <fieldset className="editor-panels" disabled={disabled}>
      <div className="boundary">
        <label>Show audio default<select aria-label="Show audio default" value={settings.show_mode} onChange={event=>{
          const value=event.target.value;
          if(value==="original" || value==="light")onShowDefault(value,settings.show_revision);
        }}>
          <option value="original">Original audio</option>
          <option value="light">Light noise reduction and leveling</option>
        </select></label>
        <label>Episode audio<select aria-label="Episode audio" value={choice} onChange={event=>{
          const value=event.target.value;
          if(value==="inherit" || value==="original" || value==="light")onChange({audio_mode:value});
        }}>
          <option value="inherit">Use show default</option>
          <option value="original">Original audio</option>
          <option value="light">Light noise reduction and leveling</option>
        </select></label>
      </div>
    </fieldset>
    <p role="status" aria-label="Effective render audio"><strong>{label(effective)}</strong>
      {choice==="inherit"?" - inherited from this show's default.":" - episode override."}</p>
    <p className="muted">The show default applies only to this RSS feed; explicit episode choices stay unchanged.
      Landscape, Reel and sample renders use this setting. Source playback, transcription and speaker detection
      always use the untouched recording. Light cleanup is local, non-neural, and can affect music or quiet speech.</p>
    <p className="muted">Changing effective audio makes older renders stale, but never changes existing files.
      Render a new sample to review it; final versions need approval again. No automatic rerenders.</p>
  </section>;
}
