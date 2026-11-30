import React,{useEffect,useState} from "react";
import {Numbering,post} from "./types";

export default function NumberingSettings({feed,settings,disabled,beforeSave,onChange}:{
  feed:string;settings:Numbering;disabled:boolean;beforeSave:()=>Promise<unknown>;
  onChange:(value:Numbering)=>Promise<void>;
}) {
  const [offset,setOffset]=useState(String(settings.offset));
  const [saving,setSaving]=useState(false);
  const [error,setError]=useState("");
  useEffect(()=>setOffset(String(settings.offset)),[settings.offset,settings.revision]);
  const parsed=Number(offset);
  return <details className="numbering-settings"><summary>Episode numbering</summary>
    <p>Publisher episode numbers take priority. Otherwise, this computer numbers the entire available RSS
      catalog oldest first, not just selected episodes. This is local numbering, not an official lifetime count.</p>
    <p>Known numbers stay fixed when the feed rolls or reorders. Exact date ties use stable episode identity;
      undated items follow dated items. Newly discovered older entries append without renumbering history.
      Dates come from RSS, never today's date.</p>
    <label>Local counting offset<input type="number" step="1" value={offset}
      disabled={disabled||saving} onChange={event=>setOffset(event.target.value)}/></label>
    <p>{settings.example_base} + {Number.isInteger(parsed)?parsed:"?"} = {
      Number.isInteger(parsed)?settings.example_base+parsed:"?"}. Applies only to local numbers.</p>
    <button disabled={disabled||saving||offset.trim()===""||!Number.isInteger(parsed)||parsed===settings.offset}
      onClick={async()=>{
        setSaving(true);setError("");
        try {
          await beforeSave();
          const next=await post<Numbering>("/show-numbering",{feed,revision:settings.revision,offset:parsed});
          await onChange(next);
        } catch(error) {setError(String(error));}
        finally {setSaving(false);}
      }}>{saving?"Saving numbering...":"Save show offset"}</button>
    {error&&<p role="alert" className="error">{error}</p>}
  </details>;
}
