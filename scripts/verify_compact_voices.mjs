import {createRequire} from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
const require=createRequire(new URL("../web/package.json",import.meta.url));
const {chromium,expect}=require("@playwright/test");
const origin=process.argv[2]||"http://127.0.0.1:8777",output=process.argv[3],before=process.argv[4]==="before";
if(!output)throw Error("Supply a synthetic screenshot directory.");
await fs.mkdir(output,{recursive:true});
const browser=await chromium.launch();
try {
  const page=await browser.newPage({viewport:{width:1280,height:1000}});
  const marker=await page.request.get(`${origin}/api/verification-fixture`);
  expect(await marker.json()).toEqual({synthetic_fixture:"rss2vid-library-v1"});
  const library=await (await page.request.get(`${origin}/api/library`)).json();
  expect(library.episodes.every(row=>row.feed==="https://example.org/studio-verification/rss")).toBe(true);
  const row=library.episodes.find(row=>row.title==="Hosts-only conversation / synthetic fixture");
  const base=await (await page.request.get(`${origin}/api/jobs/${row.job_id}?editor=true`)).json();
  const first=base.speakers.find(speaker=>speaker.person_id),other=base.speakers.find(speaker=>speaker.id!==first.id);
  const person=base.show_profile.people.find(person=>person.id===first.person_id);
  const alternative=base.show_profile.people.find(person=>person.id!==first.person_id);
  expect(alternative).toBeTruthy();
  const ids=[first.id,"70000000000000000000000000000007","10000000000000000000000000000010"];
  const durations=[1796e6,3e6,2e6],labels=["Speaker 1","Speaker 7","Speaker 10"];
  const originals=new Map(),errors=[],mutations=[];
  let state;
  // Deliberately exaggerated display durations reproduce the reported UI shape.
  // Editor responses/mutations stay in this fixture; no stored job or media changes.
  function fixture(held=false) {
    const job=structuredClone(base);
    job.show_profile.people=job.show_profile.people.map(p=>({...p,recurring_host:p.id===person.id}));
    job.workflow={phase:"ready",auto_preview:false};job.tasks=[];job.voice_undo=[];
    job.speakers=held?[{...first,label:"Speaker 1"},{...other,name:"",confirmed:false,person_id:"",
      portrait:"",portrait_confirmed:false,label:"Speaker 2"},
      {...first,id:ids[2],label:"Speaker 10",name:"",confirmed:false,person_id:"",portrait:"",portrait_confirmed:false}]:
      ids.map((id,index)=>({...first,id,label:labels[index]}));
    job.speaker_summaries=job.speakers.map((speaker,index)=>({...speaker,total_us:held?[8e6,8e6,2e6][index]:durations[index],
      turn_count:1,samples:[{turn_id:ids[index],start_us:index*2e6,end_us:index*2e6+1e6,overlap:false}]}));
    state=job;originals.clear();decorate();
  }
  function decorate() {
    state.speaker_summaries=state.speaker_summaries.map(summary=>({...summary,...state.speakers.find(s=>s.id===summary.id)}));
    const unresolved=state.speaker_summaries.filter(s=>s.total_us>=6e6&&!s.not_main&&
      !(s.name&&s.confirmed&&s.portrait&&s.portrait_confirmed)).map(s=>({
        speaker_id:s.id,label:s.label,reason:"Confirm this voice or mark it not a main speaker",total_us:s.total_us}));
    state.speaker_readiness={ready:!unresolved.length,unresolved,reasons:unresolved.map(s=>s.reason),substantial_us:6e6};
    state.voice_undo=[...originals.keys()];
  }
  fixture();
  page.on("pageerror",error=>errors.push(error.message));
  await page.route("**/api/status",route=>route.fulfill({json:{model_ready:true,speaker_model_ready:true,error:"",tools:{}}}));
  await page.route("**/api/jobs/**",async route=>{
    const request=route.request(),url=new URL(request.url());
    if(url.pathname===`/api/jobs/${base.id}`&&request.method()==="GET")
      return route.fulfill({json:state});
    if(url.pathname===`/api/jobs/${base.id}`&&request.method()==="PATCH") {
      const payload=request.postDataJSON();mutations.push({type:"patch",payload});
      state={...state,...payload,revision:state.revision+1};decorate();
      return route.fulfill({json:state});
    }
    if(url.pathname===`/api/jobs/${base.id}/people/assign`) {
      const payload=request.postDataJSON(),speaker=state.speakers.find(s=>s.id===payload.speaker_id);
      mutations.push({type:"assign",payload});originals.set(speaker.id,structuredClone(speaker));
      const selected=state.show_profile.people.find(person=>person.id===payload.person_id);
      state.speakers=state.speakers.map(s=>s.id!==speaker.id?s:selected?
        {...s,person_id:selected.id,name:selected.name,confirmed:true,portrait_confirmed:true,portrait:selected.portrait}:
        {...s,person_id:"",portrait:"",portrait_confirmed:false});
      state.revision++;decorate();return route.fulfill({json:state});
    }
    if(url.pathname===`/api/jobs/${base.id}/people/undo`) {
      const payload=request.postDataJSON();mutations.push({type:"undo",payload});
      state.speakers=state.speakers.map(s=>s.id===payload.speaker_id?originals.get(s.id):s);
      originals.delete(payload.speaker_id);state.revision++;decorate();return route.fulfill({json:state});
    }
    if(request.method()!=="GET")throw Error(`Unexpected fixture mutation: ${url.pathname}`);
    return route.continue();
  });
  const initial=JSON.stringify(state.speakers);
  await page.goto(`${origin}/#episode=${base.id}&output=episode`,{waitUntil:"domcontentloaded"});
  const voices=page.locator(".minimal-voices");
  await expect(voices).toBeVisible();
  if(before) {
    await expect(voices.locator(".voice-map")).toHaveCount(3);
    await voices.screenshot({path:path.join(output,"before.png")});
    console.log("Captured synthetic three-fragment baseline; no stored data changed.");
  } else {
    const matched=voices.locator(".matched-person");
    await expect(voices.getByRole("heading",{name:"Speakers matched",exact:true})).toBeVisible();
    await expect(matched).toHaveCount(0);
    await voices.getByRole("button",{name:"Edit speakers",exact:true}).click();
    await expect(matched).toHaveCount(1);
    await expect(voices.getByText("Speaker 7",{exact:true})).toHaveCount(0);
    await expect(voices.getByRole("button",{name:/^Listen to /})).toHaveCount(0);
    expect(JSON.stringify(state.speakers)).toBe(initial);expect(mutations).toEqual([]);
    await voices.screenshot({path:path.join(output,"after.png")});
    const summary=matched.locator(":scope > summary");
    await summary.focus();await page.keyboard.press("Enter");
    await expect(matched.locator(".voice-fragment")).toHaveCount(3);
    await expect(voices.getByText("Portrait crop",{exact:true})).toHaveCount(1);
    await expect(voices.getByText("Add a person and photo",{exact:true})).toHaveCount(0);
    await matched.getByRole("button",{name:"Listen to Speaker 7",exact:true}).click();
    await page.waitForTimeout(150);
    expect(errors).toEqual([]);
    await matched.getByLabel("Person for Speaker 7",{exact:true}).selectOption(alternative.id);
    await expect(matched).toHaveCount(2);
    expect(state.speakers.find(s=>s.id===ids[0]).person_id).toBe(person.id);
    expect(state.speakers.find(s=>s.id===ids[2]).person_id).toBe(person.id);
    const separate=voices.locator(".matched-person").filter({has:page.getByText(alternative.name,{exact:true})});
    await separate.locator(":scope > summary").click();
    await separate.getByRole("button",{name:"Undo last assignment for Speaker 7",exact:true}).click();
    await expect(matched).toHaveCount(1);
    await matched.getByLabel("Person for Speaker 7",{exact:true}).selectOption("");
    await expect(voices.getByText("Speaker 7",{exact:true})).not.toBeVisible();
    await voices.getByText("Other audio and brief fragments (1)",{exact:true}).click();
    await voices.getByRole("button",{name:"Undo last assignment for Speaker 7",exact:true}).click();
    await expect(matched).toHaveCount(1);
    await matched.getByText("Portrait crop",{exact:true}).click();
    const zoom=matched.getByLabel("Zoom",{exact:true});
    await zoom.focus();await zoom.press("Home");
    for(let index=0;index<20;index++)await zoom.press("ArrowRight");
    await expect.poll(()=>state.speakers.every(s=>s.crop.zoom===1.2)).toBe(true);
    await summary.focus();await page.keyboard.press("Enter");
    await expect(voices.getByText("Speaker 7",{exact:true})).toHaveCount(0);
    await page.setViewportSize({width:390,height:844});
    await voices.screenshot({path:path.join(output,"mobile.png")});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
    await summary.focus();await page.keyboard.press("Enter");
    await expect(matched.locator(".voice-fragment")).toHaveCount(3);
    await summary.focus();await page.keyboard.press("Enter");
    await page.setViewportSize({width:1280,height:1000});
    fixture(true);await page.reload({waitUntil:"domcontentloaded"});
    await expect(voices.locator(".matched-person")).toHaveCount(1);
    await expect(page.getByRole("button",{name:"Review voices",exact:true})).toBeVisible();
    await expect(page.getByRole("complementary",{name:"Next episode action",exact:true})).toHaveCount(0);
    await expect(voices.getByRole("button",{name:"Listen to Speaker 2",exact:true})).toBeVisible();
    await expect(voices.getByRole("button",{name:`Assign ${person.name} to Speaker 2`,exact:true})).toBeVisible();
    await expect(voices.getByRole("button",{name:"Ad, clip or other audio",exact:true})).toBeVisible();
    await expect(voices.getByText("Speaker 10",{exact:true})).not.toBeVisible();
    await voices.screenshot({path:path.join(output,"held-guest.png")});
    await voices.getByRole("button",{name:"Ad, clip or other audio",exact:true}).click();
    await expect(page.getByRole("heading",{name:"Ready to publish",exact:true})).toBeVisible();
    expect(state.speakers[0].person_id).toBe(person.id);
    expect(state.speakers[1].not_main).toBe(true);
    expect(errors).toEqual([]);
    const result={initial_resolved_summary:true,expanded_person_rows:1,initial_fragment_rows:0,expanded_fragments:3,
      scenarios:["three fragments one compact person","no initial mutation","fragment audition/reassignment/separation/undo",
        "crop once for mapped person","keyboard expansion/re-collapse","narrow layout","substantial guest visible",
        "minor unmatched disclosure","explicit not-main resolves hold"],stored_data_changed:false,errors};
    await fs.writeFile(path.join(output,"evidence.json"),JSON.stringify(result,null,2));
    console.log(JSON.stringify(result,null,2));
  }
} finally {await browser.close();}
