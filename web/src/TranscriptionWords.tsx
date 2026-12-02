import {useEffect,useState} from "react";
import {api,post,ShowProfile} from "./types";
import {errorText} from "./libraryTypes";

export default function TranscriptionWords({feed,disabled=false}:{feed:string;disabled?:boolean}) {
  const [open,setOpen]=useState(false),[profile,setProfile]=useState<ShowProfile>();
  const [text,setText]=useState(""),[busy,setBusy]=useState(false),[error,setError]=useState("");
  const [saved,setSaved]=useState(false);
  async function load() {
    const value=await api<ShowProfile>(`/show-profile?feed=${encodeURIComponent(feed)}`);
    setProfile(value);setText((value.transcription_words||[]).join("\n"));setSaved(false);setError("");
  }
  useEffect(()=>{
    let active=true;setProfile(undefined);setError("");setText("");setSaved(false);
    if(open)api<ShowProfile>(`/show-profile?feed=${encodeURIComponent(feed)}`)
      .then(value=>{if(active){setProfile(value);setText((value.transcription_words||[]).join("\n"));}})
      .catch(error=>{if(active)setError(errorText(error));});
    return()=>{active=false;};
  },[feed,open]);
  return <details onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>Transcription words</summary>
    {open&&<>
      <p className="muted">Names and BC Indigenous terms are included automatically. Add your own, one per line.</p>
      {error&&<p role="alert" className="error">{error}</p>}
      {!profile?<button className="quiet" onClick={()=>void load().catch(error=>setError(errorText(error)))}>
        Reload word list</button>:<fieldset disabled={busy||disabled}>
        <label>Podcast word list<textarea aria-label="Podcast word list" rows={4} value={text}
          onChange={event=>{setText(event.target.value);setSaved(false);}}/></label>
        <button onClick={async()=>{
          setBusy(true);setError("");setSaved(false);
          try{
            const value=await post<ShowProfile>("/show-profile/words",{feed,revision:profile.revision,
              terms:text.split(/\r?\n/).map(term=>term.trim()).filter(Boolean)});
            setProfile(value);setText((value.transcription_words||[]).join("\n"));setSaved(true);
          }catch(error){setError(errorText(error));}finally{setBusy(false);}
        }}>Save words</button>
        {error&&<button className="quiet" onClick={()=>void load().catch(error=>setError(errorText(error)))}>
          Reload saved words</button>}
        {saved&&<p role="status">Saved. New transcriptions and eligible draft refreshes will use these words.</p>}
      </fieldset>}
    </>}
  </details>;
}
