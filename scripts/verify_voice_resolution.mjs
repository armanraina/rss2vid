import {createRequire} from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
const require=createRequire(new URL("../web/package.json",import.meta.url));
const {chromium,expect}=require("@playwright/test");
const origin=process.argv[2]||"http://127.0.0.1:8777",output=process.argv[3],before=process.argv[4]==="before";
if(!output)throw Error("Supply a synthetic evidence directory.");
await fs.mkdir(output,{recursive:true});
const browser=await chromium.launch();
try {
  const page=await browser.newPage({viewport:{width:1280,height:1000}});
  expect(await(await page.request.get(`${origin}/api/verification-fixture`)).json())
    .toEqual({synthetic_fixture:"rss2vid-library-v1"});
  const library=await(await page.request.get(`${origin}/api/library`)).json();
  const row=library.episodes.find(row=>row.title==="Hosts-only conversation / synthetic fixture");
  expect(row.feed).toBe("https://example.org/studio-verification/rss");
  const saved=await(await page.request.get(`${origin}/api/jobs/${row.job_id}?editor=true`)).json();
  const person={...saved.show_profile.people[0],name:"Host One",recurring_host:true};
  const secondHost={...saved.show_profile.people[1],name:"Host Two",recurring_host:true};
  const formerGuests=["Former Guest One","Former Guest Two"].map((name,i)=>({...person,id:(i+700).toString(16).padStart(32,"0"),
    name,recurring_host:false}));
  const template=saved.speakers.find(group=>group.person_id===person.id);
  expect(template).toBeTruthy();
  const speakers=Array.from({length:19},(_,i)=>({...template,id:(i+100).toString(16).padStart(32,"0"),
    label:`Speaker ${i+1}`,person_id:i<8?person.id:"",name:i<8?person.name:"",
    confirmed:i<8,portrait:i<8?template.portrait:"",portrait_confirmed:i<8,not_main:false}));
  const job={...saved,title:"Synthetic multi-fragment guest and remaining voice review",revision:100,
    show_profile:{...saved.show_profile,voice_matching_enabled:true,auto_reuse_hosts_enabled:true,people:[person,secondHost,...formerGuests]},
    duration_us:3196000000,speakers,speaker_turns:[],cues:[],tasks:[],artifacts:[],library_item:{
      id:"e".repeat(32),status:"held",origin:"manual",message:"Previous speaker hold"},
    workflow:{auto_preview:true,phase:"held",preview_pending:false},unclustered_decisions:[],
    speaker_summaries:speakers.map((group,i)=>({...group,total_us:i===0?2308000000:i<8?2000000:31000000,
      samples:[{start_us:0,end_us:1500000,overlap:false}]}))};
  // Keep the existing self-created source for bounded audio playback.
  job.cues=saved.cues;
  let passages=Array.from({length:6},(_,i)=>({start_us:i*12000000,end_us:(i+1)*12000000}));
  const calls=[],errors=[];
  let rejectNextPassage=false;
  function resolve(){
    const unresolved=job.speakers.filter(group=>!group.portrait_confirmed&&!group.not_main).map(group=>({
      speaker_id:group.id,label:group.label,total_us:31000000,reason:"Confirm this voice."}));
    const total=passages.reduce((sum,p)=>sum+p.end_us-p.start_us,0);
    if(total>=30000000)unresolved.push({speaker_id:"",label:"Unknown / unclustered",total_us:total,reason:"Unclustered speech needs review"});
    job.speaker_readiness={ready:!unresolved.length,unresolved,reasons:unresolved.map(group=>group.reason),
      substantial_us:30000000,threshold_reason:"Synthetic existing main-speaker threshold",unclustered_passages:passages};
  }
  resolve();
  await page.route("**/api/**",async route=>{
    const request=route.request(),url=new URL(request.url()),method=request.method();
    if(url.pathname===`/api/jobs/${job.id}`&&method==="GET")return route.fulfill({json:job});
    if(url.pathname===`/api/jobs/${job.id}/preview`&&before){
      calls.push({kind:"old-preview-on-open"});return route.fulfill({json:job});
    }
    if(method==="POST"&&url.pathname===`/api/jobs/${job.id}/people/assign`){
      const body=request.postDataJSON();expect(body.revision).toBe(job.revision);
      const group=job.speakers.find(group=>group.id===body.speaker_id);
      Object.assign(group,{person_id:person.id,name:person.name,confirmed:true,portrait:template.portrait,portrait_confirmed:true});
      calls.push({kind:"assign",speaker_id:group.id});job.revision++;resolve();return route.fulfill({json:job});
    }
    if(method==="POST"&&url.pathname===`/api/library/jobs/${job.id}/unclustered`){
      const body=request.postDataJSON();expect(body.revision).toBe(job.revision);
      if(rejectNextPassage){
        rejectNextPassage=false;
        return route.fulfill({status:503,json:{detail:"Synthetic temporary save failure. Retry this passage."}});
      }
      expect(body.not_main).toBe(true);
      expect(body.start_us).toBe(passages[0].start_us);expect(body.end_us).toBe(passages[0].end_us);
      expect(body.end_us-body.start_us).toBeLessThanOrEqual(12000000);
      calls.push({kind:"passage",start_us:body.start_us,end_us:body.end_us});
      passages=passages.slice(1);job.revision++;resolve();return route.fulfill({json:job});
    }
    if(method!=="GET") {
      calls.push({unexpected:url.pathname});
      return route.fulfill({status:409,json:{detail:"Synthetic test forbids real edits, rendering and transfers."}});
    }
    return route.continue();
  });
  page.on("pageerror",error=>errors.push(error.message));
  await page.goto(`${origin}/#episode=${job.id}&output=episode`);
  await expect(page.getByRole("heading",{name:job.title,exact:true})).toBeVisible();
  if(before){
    await expect(page.getByRole("heading",{name:"A voice needs your attention",exact:true})).toBeVisible();
    await page.screenshot({path:path.join(output,"before.png")});
  }else{
    await expect(page.getByRole("complementary",{name:"Next episode action"})).toHaveCount(0);
    await expect(page.getByRole("button",{name:"Resolve episode voices",exact:true})).toHaveCount(0);
    await expect(page.getByRole("checkbox",{name:/I listened to all/})).toHaveCount(0);
    await expect(page.locator(".voice-map")).toHaveCount(1);
    await expect(page.locator(".matched-person")).toHaveCount(1);
    await expect(page.locator(".voice-fragment")).toHaveCount(0);
    await expect(page.getByRole("button",{name:/^Assign Host One/})).toBeVisible();
    await expect(page.getByRole("button",{name:/^Assign Host Two/})).toBeVisible();
    await expect(page.getByRole("button",{name:/^Assign Former Guest/})).toHaveCount(0);
    await expect(page.getByText("Remember this voice locally",{exact:true})).toHaveCount(0);
    expect(calls).toEqual([]);
    await page.screenshot({path:path.join(output,"unresolved.png")});
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
    await page.screenshot({path:path.join(output,"unresolved-mobile.png")});
    await page.setViewportSize({width:1280,height:1000});
    await page.getByRole("button",{name:"Review voices",exact:true}).focus();await page.keyboard.press("Enter");
    await expect(page.getByRole("region",{name:"Episode voice review",exact:true})).toBeFocused();
    await page.screenshot({path:path.join(output,"one-item.png")});
    const search=page.locator(".person-group .saved-person-search");
    await search.locator("summary").click();
    await search.getByLabel("Search saved people",{exact:true}).fill("Former Guest One");
    await expect(search.getByRole("button",{name:/^Assign Former Guest One/})).toBeVisible();
    await search.locator("summary").click();
    for(let i=0;i<11;i++){
      await page.getByRole("button",{name:/^Assign /}).first().click();
      await expect.poll(()=>calls.filter(call=>call.kind==="assign").length).toBe(i+1);
    }
    await expect(page.getByRole("article",{name:"Unassigned speech passage",exact:true})).toBeVisible();
    const passageChoices=page.locator(".unclustered-review");
    await expect(passageChoices.getByRole("button",{name:"Match this passage to Host One",exact:true})).toBeVisible();
    await expect(passageChoices.getByRole("button",{name:/^Match this passage to Former Guest/})).toHaveCount(0);
    await passageChoices.locator(".saved-person-search summary").click();
    await passageChoices.getByLabel("Search saved people",{exact:true}).fill("Former Guest Two");
    await expect(passageChoices.getByRole("button",{name:"Match this passage to Former Guest Two",exact:true})).toBeVisible();
    await passageChoices.locator(".saved-person-search summary").click();
    await page.getByRole("button",{name:"Listen to this passage",exact:true}).click();
    const media=page.locator('audio[aria-label="Listen to original episode"]');
    await expect.poll(()=>media.evaluate(audio=>audio.currentTime)).toBeGreaterThan(.1);
    await media.evaluate(audio=>audio.pause());
    await expect(page.locator(".voice-review-prompt")).toBeVisible();
    expect(calls.filter(call=>call.kind==="passage")).toEqual([]);
    await page.screenshot({path:path.join(output,"bounded-passage.png")});
    rejectNextPassage=true;
    await page.getByRole("button",{name:"Not a main speaker for this passage",exact:true}).click();
    await expect(page.getByRole("alert")).toContainText("Synthetic temporary save failure");
    await expect(page.locator(".voice-review-prompt")).toBeVisible();
    expect(calls.filter(call=>call.kind==="passage")).toEqual([]);
    for(let i=0;i<4;i++){
      await page.getByRole("button",{name:"Not a main speaker for this passage",exact:true}).click();
      await expect.poll(()=>calls.filter(call=>call.kind==="passage").length).toBe(i+1);
      if(i<3)await expect(page.locator(".voice-review-prompt")).toBeVisible();
    }
    await expect(page.getByRole("heading",{name:"Speakers matched",exact:true})).toBeVisible();
    await expect(page.getByText("Map voices below now; you do not need to wait for encoding.",{exact:true})).toHaveCount(0);
    await expect(page.getByRole("heading",{name:"Ready to prepare full video",exact:true})).toBeVisible();
    await expect(page.locator(".voice-review-prompt")).toHaveCount(0);
    await expect(page.locator(".voice-fragment,.voice-map")).toHaveCount(0);
    await expect(page.getByRole("complementary",{name:"Next episode action",exact:true})).toBeVisible();
    await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:path.join(output,"resolved.png")});
    const decisions=calls.length;
    await page.reload();
    await expect(page.getByRole("heading",{name:"Speakers matched",exact:true})).toBeVisible();
    expect(calls.length).toBe(decisions);
    await page.getByRole("button",{name:"Edit speakers",exact:true}).click();
    await expect(page.locator(".matched-person")).toHaveCount(1);
    await expect(page.locator(".voice-fragment")).toHaveCount(0);
    await page.locator(".matched-person>summary").focus();await page.keyboard.press("Enter");
    await expect(page.locator(".voice-fragment")).toHaveCount(19);
    await page.locator(".matched-person>summary").click();
    await expect(page.locator(".voice-fragment")).toHaveCount(0);
    await page.getByRole("button",{name:"Done editing speakers",exact:true}).click();
    await page.setViewportSize({width:390,height:844});
    await page.getByRole("heading",{name:"Speakers matched",exact:true}).scrollIntoViewIfNeeded();
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
    await page.screenshot({path:path.join(output,"mobile.png")});
    expect(errors).toEqual([]);expect(calls.some(call=>call.unexpected)).toBe(false);
    const evidence={initial_mapped_fragments:8,initial_unresolved_groups:11,initial_unassigned_passages:6,
      one_decision_item_at_a_time:true,no_voice_sidebar:true,bounded_playback:true,passage_decisions:calls.filter(call=>call.kind==="passage"),
      listening_alone_is_not_a_decision:true,host_only_quick_choices:true,returning_guest_search:true,no_episode_enable_controls:true,
      failed_save_preserves_current_passage:true,unresolved_mobile_without_overflow:true,
      other_passages_preserved:passages.length,ready:job.speaker_readiness.ready,reload_without_mutation:true,
      grouped_person_rows:1,explicit_correction_fragments:19,no_real_mutations_or_media_jobs:true,errors};
    await fs.writeFile(path.join(output,"evidence.json"),JSON.stringify(evidence,null,2));console.log(JSON.stringify(evidence,null,2));
  }
}finally{await browser.close();}
