// Real fixture API + task execution + compiled UI. Only synthetic speech metadata/embeddings.
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {randomUUID} from "node:crypto";
import {once} from "node:events";
import {mkdir,rm,writeFile} from "node:fs/promises";
import {resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {test} from "node:test";
import {chromium,expect} from "@playwright/test";

test("existing held episode auto-matches after capture, without Match or Listen, and survives reload",{timeout:60000},async t=>{
  const project=resolve(".."),folder=resolve(project,".pytest_cache\\host-followup-e2e");
  await mkdir(folder,{recursive:true});
  const nonce=randomUUID(),root=resolve(folder,`service-${nonce}`),origin="http://127.0.0.1:8779";
  const service=spawn(resolve(project,".venv\\Scripts\\python.exe"),[
    "tests\\host_followup_fixture.py",root,nonce],{cwd:project,stdio:["ignore","pipe","pipe"]});
  let log="";service.stdout.on("data",data=>log+=data);service.stderr.on("data",data=>log+=data);
  let browser,metadata;
  t.after(async()=>{
    await browser?.close();
    if(metadata)try{await fetch(`${origin}/api/fixture/stop`,{method:"POST",
      headers:{Origin:origin,"Content-Type":"application/json",Connection:"close"},
      body:JSON.stringify({nonce}),signal:AbortSignal.timeout(2000)});}catch{}
    if(service.exitCode===null)
      await Promise.race([once(service,"exit"),delay(5000)]);
    if(service.exitCode===null){service.kill();await once(service,"exit");}
    service.stdout.destroy();service.stderr.destroy();
    await rm(root,{recursive:true,force:true,maxRetries:20,retryDelay:100});
  });
  for(let i=0;i<75;i++){
    if(service.exitCode!==null)throw new Error(`Fixture failed: ${log}`);
    try{const response=await fetch(`${origin}/api/fixture`,{headers:{Connection:"close"}});const value=await response.json();
      if(value.nonce===nonce){metadata=value;break;}}catch{}
    await delay(200);
  }
  assert.ok(metadata,`Owned fixture was not responsive: ${log}`);
  browser=await chromium.launch();
  const page=await browser.newPage(),mutations=[],errors=[],libraryReads=[];
  const state=(category,stage,next_action,message,extra={})=>({category,stage,next_action,message,
    progress_percent:null,eta_seconds:null,queue_position:null,...extra});
  const rendering=state("working","Rendering video","Open progress","Rendering video",
    {progress_percent:45,eta_seconds:180});
  page.on("pageerror",error=>errors.push(error.message));
  page.on("request",request=>{if(request.method()==="POST")mutations.push(new URL(request.url()).pathname);});
  await page.route(/\/api\/library(?:\?.*)?$/,route=>{
    const tag='"synthetic-library-v1"',sent=route.request().headers()["if-none-match"];
    libraryReads.push(sent);
    if(sent===tag)return route.fulfill({status:304,headers:{ETag:tag}});
    return route.fulfill({headers:{ETag:tag},json:{
    shows:[{feed:metadata.feed,title:"Synthetic show"}],episodes:[{feed:metadata.feed,identity:"synthetic",
      title:metadata.title,job_id:metadata.id,status:"held",duration_us:240e6,enclosures:[],
      state:state("needs_you","Needs your input","Match voices","Name the guest and choose a photo.")},
      ...[true,false].map((saved,index)=>({feed:metadata.feed,identity:`review-${index}`,
        title:`Synthetic review ${index}`,job_id:metadata.id,status:"review",
        version_check_required:saved,duration_us:240e6,enclosures:[],
        state:state("review","Full video saved","Open review","Review the saved full video.")})),
      ...[{identity:"working",title:"Synthetic rendering",status:"preparing",state:rendering},
        {identity:"queued",title:"Synthetic queued",status:"preparing",
          state:state("working","Queued","Open progress","Waiting for local work.",{queue_position:2})},
        {identity:"done",title:"Synthetic uploaded",status:"uploaded",
          state:state("done","Uploaded privately","View episode","Private upload accepted.")}]
        .map(row=>({...row,feed:metadata.feed,job_id:metadata.id,duration_us:240e6,enclosures:[]}))],counts:{}}});
  });
  await page.route("**/api/status",route=>route.fulfill({json:{model_ready:true,speaker_model_ready:true}}));
  const photoItems=Array.from({length:3},(_,index)=>({id:String(index+1).repeat(64),kind:"commons",
    thumbnail:"data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==",
    title:`Photo ${index+1}`,author:"BC NDP",license:"CC BY 2.0",
    source_url:"https://commons.wikimedia.org/wiki/File:Christine_Boyle.jpg",
    license_url:"https://creativecommons.org/licenses/by/2.0/"}));
  let photoReads=0;
  await page.route("**/api/jobs/*/photos?*",route=>{
    photoReads++;return route.fulfill({json:{items:photoItems,message:""}});
  });
  await page.route("**/api/library/artwork/resolve",route=>route.fulfill({json:{has_artwork:false}}));
  let guestQueueReads=0;
  await page.route("**/api/library/guests?*",route=>{
    guestQueueReads++;
    return route.fulfill({json:{total:1,offset:0,has_more:false,items:[{job_id:metadata.id,
      title:metadata.title,name:"Christine Boyle",speaker_id:"a".repeat(32),label:"Speaker 1",
      total_us:120e6,remaining:1}]}});
  });
  await page.goto(origin);
  await expect(page.locator('.library-row[data-status="review"] .row-primary')).toHaveText(["Open review","Open review"]);
  assert.equal(guestQueueReads,0,"The initial library must not load a guest queue in the background");
  assert.equal(photoReads,0,"The initial library must not search for guest photos");
  let cleanupReads=0,cleanupPosts=0;
  const cleanupId="e".repeat(32),cleanupItem="f".repeat(64);
  await page.route("**/api/cleanup",route=>{
    cleanupReads++;
    return route.fulfill({json:{id:cleanupId,expires:Date.now()/1000+900,pending:[],skipped:{},
      items:[{id:cleanupItem,kind:"draft",path:"jobs\\synthetic\\outputs\\old",
        episode:"Synthetic old draft",bytes:1024}]}});
  });
  await page.route(`**/api/cleanup/${cleanupId}`,route=>{
    cleanupPosts++;
    assert.deepEqual(route.request().postDataJSON(),{selected:[cleanupItem],confirmed:true});
    return route.fulfill({json:{state:"complete",message:"Selected cleanup completed.",
      freed_bytes:1024,archived:[]}});
  });
  await page.getByText("Local setup and diagnostics",{exact:true}).click();
  await page.getByText("Storage cleanup",{exact:true}).click();
  const cleanupPanel=page.getByRole("region",{name:"Storage cleanup",exact:true});
  await expect(cleanupPanel.getByRole("button",{name:"Review cleanup",exact:true})).toBeVisible();
  assert.equal(cleanupReads,0,"Opening diagnostics must not automatically scan for cleanup");
  await cleanupPanel.getByRole("button",{name:"Review cleanup",exact:true}).click();
  const cleanupAction=cleanupPanel.getByRole("button",{name:"Clean selected items",exact:true});
  await expect(cleanupAction).toBeDisabled();
  await cleanupPanel.getByRole("checkbox",{name:/Delete superseded draft/}).check();
  await expect(cleanupAction).toBeDisabled();
  assert.equal(cleanupPosts,0);
  await cleanupPanel.getByRole("checkbox",{name:"I reviewed the selected cleanup and confirm it.",exact:true}).check();
  await cleanupAction.click();
  await expect(cleanupPanel.getByRole("status")).toContainText("Selected cleanup completed.");
  assert.equal(cleanupReads,1);
  assert.equal(cleanupPosts,1);
  await page.getByText("Local setup and diagnostics",{exact:true}).click();
  await page.getByRole("button",{name:"Name guests",exact:true}).click();
  await expect(page.getByRole("heading",{name:"Christine Boyle",exact:true})).toBeVisible();
  await expect(page.getByRole("button",{name:"Name guest",exact:true})).toBeVisible();
  await page.getByRole("button",{name:"Episodes",exact:true}).click();
  await expect(page.getByText("Name the guest and choose a photo.",{exact:false})).toBeVisible();
  await page.getByLabel("Show episodes",{exact:true}).selectOption("working");
  await expect(page.locator(".library-row")).toHaveCount(2);
  await expect(page.locator(".row-state").first()).toContainText("45%");
  await expect(page.locator(".row-state").last()).toContainText("Queue #2");
  await page.getByLabel("Show episodes",{exact:true}).selectOption("done");
  await expect(page.locator(".library-row")).toHaveCount(1);
  await expect(page.locator(".row-state")).toContainText("Uploaded privately");
  await page.getByLabel("Show episodes",{exact:true}).selectOption("all");
  const jobPath=new RegExp(`/api/jobs/${metadata.id}\\?editor=true$`);
  const realJob=await(await page.request.get(`${origin}/api/jobs/${metadata.id}?editor=true`)).json();
  await page.route(jobPath,route=>route.fulfill({json:{...realJob,state:rendering,
    speaker_readiness:{...realJob.speaker_readiness,ready:true,unresolved:[]},
    tasks:[{id:"synthetic-progress",status:"running",kind:"render",progress:.45,message:"",cancel:0}]}}));
  await page.locator(".library-row").filter({hasText:"Synthetic rendering"}).getByRole("button",{name:"Open progress",exact:true}).click();
  await expect(page.getByRole("progressbar",{name:"Rendering video",exact:true})).toHaveAttribute("value","45");
  await expect(page.getByText("45% · About 3 min left",{exact:true})).toBeVisible();
  await expect(page.getByText("Working locally...",{exact:true})).toHaveCount(0);
  await page.getByRole("button",{name:"Back to episode library",exact:true}).click();
  await page.unroute(jobPath);
  await expect.poll(()=>libraryReads.filter(Boolean).length,{timeout:8000}).toBeGreaterThan(0);
  await page.evaluate(()=>{Object.defineProperty(document,"hidden",{get:()=>true,configurable:true});
    document.dispatchEvent(new Event("visibilitychange"));});
  const hiddenReads=libraryReads.length;
  await delay(5400);
  assert.equal(libraryReads.length,hiddenReads,"A hidden tab must not keep polling the catalog");
  await page.evaluate(()=>{Object.defineProperty(document,"hidden",{get:()=>false,configurable:true});
    document.dispatchEvent(new Event("visibilitychange"));});
  await expect.poll(()=>libraryReads.length).toBeGreaterThan(hiddenReads);
  await page.getByRole("button",{name:`Details and actions for ${metadata.title}`,exact:true}).click();
  await page.getByRole("button",{name:"Audio source…",exact:true}).click();
  await expect(page.getByText("Preparing known host voices for this podcast. No sample selection is needed.",{exact:true})).toBeVisible();
  const editorLibraryReads=libraryReads.length;
  await delay(5400);
  assert.equal(libraryReads.length,editorLibraryReads,"An open episode must suspend the background library poll");
  const advance=phase=>page.evaluate(async phase=>{
    const response=await fetch("/api/fixture/advance",{method:"POST",
      headers:{"Content-Type":"application/json"},body:JSON.stringify({phase})});
    if(!response.ok)throw new Error(await response.text());
    return response.json();
  },phase);
  const capture=await advance("capture");
  assert.equal(capture.tasks[0].kind,"voice-match");
  await expect(page.getByText(/Matching known hosts automatically/)).toBeVisible();
  await expect(page.getByRole("button",{name:"Match known hosts",exact:true})).toHaveCount(0);
  await page.screenshot({path:resolve(folder,"capture-ready-comparison-queued.png"),fullPage:true});
  await advance("compare");
  async function matched(){
    for(const host of metadata.hosts){
      const person=page.getByRole("group",{name:`Matched person ${host.name}`,exact:true});
      await expect(person).toBeVisible();
      await expect(person.locator("summary img")).toHaveCount(1);
      await expect.poll(()=>person.locator("summary img").evaluate(image=>image.complete&&image.naturalWidth>0)).toBe(true);
      await expect(person.getByRole("button",{name:"Listen",exact:true})).toHaveCount(0);
    }
    await expect(page.getByRole("region",{name:"Unmatched Speaker 3",exact:true})).toBeVisible();
  }
  await matched();
  await page.screenshot({path:resolve(folder,"hosts-auto-matched.png"),fullPage:true});
  await page.reload();
  await matched();
  await page.setViewportSize({width:390,height:844});
  await page.screenshot({path:resolve(folder,"hosts-auto-matched-reloaded-mobile.png"),fullPage:true});
  const idle=await advance("idle");
  assert.deepEqual(idle.queued,[[],[],[],[]]);
  assert.equal(idle.tasks.length,1);assert.equal(idle.calls,5);
  assert.equal(mutations.filter(path=>path.endsWith("/hosts/compare")||path.endsWith("/people/assign")).length,0);
  const reelJob=await (await page.request.get(`${origin}/api/jobs/${metadata.id}?editor=true`)).json();
  reelJob.tasks=[];reelJob.duration_us=1200e6;reelJob.clips=[];
  reelJob.cues=[[965,966],[970,972.14],[980,985],[1058,1060]].map(([start,end],index)=>({
    id:String(index+1).padStart(32,"0"),start_us:Math.round(start*1e6),end_us:Math.round(end*1e6),
    text:`Synthetic sentence ${index+1}`,speaker:"",speaker_id:"",confirmed:false,words:[]}));
  let picks=0;
  const voiceEdits=[];
  await page.route(new RegExp(`/api/jobs/${metadata.id}(?:\\?.*)?$`),route=>{
    if(route.request().method()==="PATCH"){
      const patch=route.request().postDataJSON();voiceEdits.push(patch);
      Object.assign(reelJob,patch,{revision:reelJob.revision+1});
      reelJob.speaker_summaries=reelJob.speaker_summaries.map(summary=>({
        ...summary,...reelJob.speakers.find(group=>group.id===summary.id)}));
    }
    return route.fulfill({json:reelJob});
  });
  await page.route(`**/api/jobs/${metadata.id}/reels/pick`,route=>{
    picks++;return route.fulfill({json:reelJob});
  });
  await page.reload();
  await page.getByRole("button",{name:/^Reels Instagram/}).click();
  await expect(page.getByRole("heading",{name:"Reels",exact:true})).toBeVisible();
  await expect(page.getByText(/not semantic highlight AI|No Instagram connection|No cue editing/)).toHaveCount(0);
  await page.getByText("Pick from script",{exact:true}).click();
  await page.getByLabel(/^Start at/).selectOption(reelJob.cues[0].id);
  await page.getByLabel(/^End after/).selectOption(reelJob.cues[1].id);
  await expect(page.getByRole("status").filter({hasText:"Pick at least 15 s"})).toContainText("8 s more");
  await expect(page.getByRole("button",{name:"Keep selection as reel",exact:true})).toBeDisabled();
  await page.getByLabel(/^End after/).selectOption(reelJob.cues[3].id);
  await expect(page.getByRole("status").filter({hasText:"Keep it under 90 s"})).toContainText("5 s shorter");
  await expect(page.getByRole("button",{name:"Keep selection as reel",exact:true})).toBeDisabled();
  assert.equal(picks,0);
  await page.getByLabel(/^End after/).selectOption(reelJob.cues[2].id);
  await expect(page.getByRole("button",{name:"Keep selection as reel",exact:true})).toBeEnabled();
  await page.getByRole("button",{name:"Keep selection as reel",exact:true}).click();
  await expect.poll(()=>picks).toBe(1);
  await page.screenshot({path:resolve(folder,"reels-valid-selection-mobile.png"),fullPage:true});
  const guest=reelJob.speakers.find(group=>!group.person_id),alias="f".repeat(32),other="9".repeat(32);
  reelJob.speakers.push({...guest,id:alias,label:"Speaker 4",same_voice_as:guest.id},
    {...guest,id:other,label:"Speaker 5",not_main:true});
  const summary=reelJob.speaker_summaries.find(group=>group.id===guest.id);
  summary.total_us=100e6;
  reelJob.speaker_summaries.push({...summary,...reelJob.speakers.at(-2),total_us:40e6},
    {...summary,...reelJob.speakers.at(-1),total_us:20e6});
  reelJob.voice_matching={...reelJob.voice_matching,likely_guest_id:guest.id,suggestions:[],
    defaults:[{speaker_id:other,kind:"other",reason:"No close acoustic match."}]};
  reelJob.guest_name_suggestion="Christine Boyle";
  reelJob.speaker_readiness={...reelJob.speaker_readiness,ready:false,
    unresolved:[{speaker_id:guest.id,total_us:140e6,label:guest.label,reason:"Name this guest"}]};
  await page.reload();
  await page.getByRole("button",{name:/^Full episode/}).click();
  await expect(page.getByRole("heading",{name:"Likely guest",exact:true})).toBeVisible();
  await expect(page.getByRole("textbox",{name:`Person name for ${guest.label}`,exact:true})).toBeVisible();
  await expect(page.getByRole("textbox",{name:`Person name for ${guest.label}`,exact:true})).toHaveValue("Christine Boyle");
  await expect(page.getByRole("button",{name:"Use photo 1",exact:true})).toBeVisible();
  await expect(page.getByRole("button",{name:/^Use photo \d$/})).toHaveCount(3);
  await expect(page.getByRole("button",{name:"Use photo 1",exact:true})).toBeDisabled();
  await expect(page.getByText("Grouped fragments (2)",{exact:true})).toBeVisible();
  const otherAudio=page.getByText("Other audio and brief fragments (1)",{exact:true});
  await otherAudio.focus();await otherAudio.press("Enter");
  await expect(page.getByText("No close acoustic match.",{exact:true})).toBeVisible();
  await expect(page.getByRole("button",{name:"Review as speaker",exact:true})).toBeVisible();
  await page.screenshot({path:resolve(folder,"guest-group-and-reversible-other-mobile.png"),fullPage:true});
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
  await page.getByRole("button",{name:"Review as speaker",exact:true}).click();
  await expect.poll(()=>voiceEdits.length).toBe(1);
  assert.equal(voiceEdits[0].speakers.find(group=>group.id===other).not_main,false);
  await page.getByText("Grouped fragments (2)",{exact:true}).click();
  await page.getByRole("button",{name:"Review separately",exact:true}).click();
  await expect.poll(()=>voiceEdits.length).toBe(2);
  assert.equal(voiceEdits[1].speakers.find(group=>group.id===alias).same_voice_as,"");
  reelJob.speaker_readiness.unclustered_passages=Array.from({length:39},(_,i)=>({
    start_us:i*3e6,end_us:i*3e6+500000}));
  reelJob.voice_passages={policy:"synthetic",context:"synthetic",items:[{
    id:"8".repeat(32),start_us:10e6,end_us:12e6,kind:"transition",
    reason:"Speaker change aligned to a caption boundary or local pause.",parts:[]}]};
  let corrected=0;
  await page.route(`**/api/library/jobs/${metadata.id}/voice-decisions/review`,route=>{
    corrected++;reelJob.revision++;reelJob.voice_passages.items[0].kind="review";
    return route.fulfill({json:reelJob});
  });
  await page.reload();
  await expect(page.getByText("1 review item remaining. Several items can belong to the same person.",{exact:true})).toBeVisible();
  await expect(page.getByRole("heading",{name:"Unassigned passage",exact:true})).toHaveCount(0);
  const automatic=page.getByText("Automatic voice decisions",{exact:true});
  await automatic.focus();await automatic.press("Enter");
  await expect(page.getByRole("button",{name:"Review this decision",exact:true})).toBeVisible();
  await page.screenshot({path:resolve(folder,"timeline-gaps-compact-mobile.png"),fullPage:true});
  await page.getByRole("button",{name:"Review this decision",exact:true}).click();
  await expect.poll(()=>corrected).toBe(1);
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
  reelJob.speaker_readiness.unresolved=[{speaker_id:guest.id,total_us:100e6,label:guest.label,reason:"Review"},
    {speaker_id:alias,total_us:40e6,label:"Speaker 4",reason:"Review"}];
  reelJob.voice_matching.likely_guest_id=guest.id;
  let excluded=0;
  await page.route(`**/api/library/jobs/${metadata.id}/speakers/exclude`,route=>{
    excluded++;assert.equal(route.request().postDataJSON().speaker_id,guest.id);
    reelJob.revision++;reelJob.speakers.find(group=>group.id===guest.id).not_main=true;
    reelJob.speaker_readiness.unresolved=reelJob.speaker_readiness.unresolved.slice(1);
    reelJob.voice_matching.likely_guest_id=alias;
    reelJob.speaker_summaries=reelJob.speaker_summaries.map(summary=>({
      ...summary,...reelJob.speakers.find(group=>group.id===summary.id)}));
    return route.fulfill({json:reelJob});
  });
  await page.reload();
  await page.getByRole("textbox",{name:`Person name for ${guest.label}`,exact:true}).fill("Do not carry this");
  await page.getByRole("checkbox",{name:"I have image rights and this photo belongs to the person I named.",exact:true}).check();
  await page.getByRole("button",{name:"Ad, clip or other audio",exact:true}).click();
  await expect.poll(()=>excluded).toBe(1);
  await expect(page.getByRole("heading",{name:"Likely guest",exact:true})).toBeVisible();
  await expect(page.getByRole("textbox",{name:"Person name for Speaker 4",exact:true})).toBeVisible();
  await expect(page.getByRole("textbox",{name:"Person name for Speaker 4",exact:true})).toHaveValue("Christine Boyle");
  await expect(page.getByRole("checkbox",{name:"I have image rights and this photo belongs to the person I named.",exact:true})).not.toBeChecked();
  await expect(page.getByText("1 review item remaining. Several items can belong to the same person.",{exact:true})).toBeVisible();
  const rights=page.getByRole("checkbox",{name:"I have image rights and this photo belongs to the person I named.",exact:true});
  await rights.check();
  await page.getByRole("textbox",{name:"Person name for Speaker 4",exact:true}).fill("Different name");
  await expect(rights).not.toBeChecked();
  await page.getByRole("textbox",{name:"Person name for Speaker 4",exact:true}).fill("Christine Boyle");
  let photoSelections=0;
  await page.route(`**/api/jobs/${metadata.id}/photos/select`,route=>{
    const body=route.request().postDataJSON();photoSelections++;
    assert.equal(body.name,"Christine Boyle");assert.equal(body.speaker_id,alias);
    assert.equal(body.candidate_id,photoItems[0].id);assert.equal(body.rights_confirmed,true);
    reelJob.revision++;
    Object.assign(reelJob.speakers.find(group=>group.id===alias),{
      name:"Christine Boyle",confirmed:true,portrait_confirmed:true,person_id:"7".repeat(32),
      portrait:reelJob.show_profile.people[0].portrait,not_main:false});
    reelJob.speaker_readiness={...reelJob.speaker_readiness,ready:true,unresolved:[]};
    return route.fulfill({json:reelJob});
  });
  await expect(page.getByRole("button",{name:"Use photo 1",exact:true})).toBeVisible();
  await rights.check();
  await page.getByRole("button",{name:"Use photo 1",exact:true}).click();
  await expect.poll(()=>photoSelections).toBe(1);
  const paragraph=reelJob.cues[0];
  reelJob.tasks=[{id:"e".repeat(32),kind:"transcript-refresh",status:"running",progress:.2,
    message:"Refreshing draft spellings"}];
  paragraph.text="These ridings decide the provincial election.";
  reelJob.transcript_corrections=[{id:"f".repeat(32),cue_id:paragraph.id,status:"applied",
    before:"These writings decide the provincial election.",after:paragraph.text,
    edits:[{before:"writings",after:"ridings",source:"GitHub Copilot"}]}];
  await page.reload();
  await page.getByText("Edit script",{exact:true}).click();
  await page.getByText("Spelling changes (1)",{exact:true}).click();
  await expect(page.getByText("writings → ridings",{exact:true})).toBeVisible();
  await page.getByRole("button",{name:"Undo spelling change",exact:true}).click();
  await expect(page.getByRole("textbox",{name:"Script paragraph 1",exact:true})).toHaveValue(
    "These writings decide the provincial election.");
  await expect.poll(()=>voiceEdits.at(-1)?.cues?.[0]?.text).toBe("These writings decide the provincial election.");
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
  assert.deepEqual(errors,[]);
  let youtubeConfigured=false;
  await page.route("**/api/youtube/status",route=>route.fulfill({json:{
    configured:youtubeConfigured,channel:null,
    message:youtubeConfigured?"":"Save your Google Desktop client as youtube-client.json in Studio's data folder."}}));
  async function youtubeSettings(){
    await page.goto(origin);
    await page.getByRole("button",{name:"Settings",exact:true}).click();
    await page.locator("summary").filter({hasText:/^YouTube account$/}).click();
  }
  await youtubeSettings();
  await expect(page.getByRole("button",{name:"Connect YouTube",exact:true})).toBeDisabled();
  await expect(page.getByRole("link",{name:"Google Cloud",exact:true})).toHaveCount(0);
  const notice=page.getByText("RSS2Vid uses YouTube API Services.",{exact:false});
  await expect(notice).not.toBeVisible();
  await page.getByText("Privacy and YouTube terms",{exact:true}).click();
  await expect(notice).toBeVisible();
  youtubeConfigured=true;
  await youtubeSettings();
  const connect=page.getByRole("button",{name:"Connect YouTube",exact:true});
  await expect(connect).toBeDisabled();
  await page.getByRole("checkbox",{name:/I agree to this privacy notice/}).check();
  await expect(connect).toBeEnabled();
  assert.equal(mutations.filter(path=>path==="/api/youtube/connect").length,0);
  const nativeWords="hən̓q̓əmin̓əm̓\nSḵwx̱wú7mesh sníchim";
  await expect(page.getByRole("textbox",{name:"Podcast word list",exact:true})).not.toBeVisible();
  await page.getByText("Transcription words",{exact:true}).click();
  await page.getByRole("textbox",{name:"Podcast word list",exact:true}).fill(nativeWords);
  await page.getByRole("button",{name:"Save words",exact:true}).click();
  await expect(page.getByRole("status").filter({hasText:"Saved. New transcriptions"})).toBeVisible();
  await youtubeSettings();
  await page.getByText("Transcription words",{exact:true}).click();
  await expect(page.getByRole("textbox",{name:"Podcast word list",exact:true})).toHaveValue(nativeWords);
  async function cameraSettings() {
    await page.goto(origin);
    await page.getByRole("button",{name:"App defaults",exact:true}).click();
    await expect(page.getByRole("checkbox",{name:"Show logo",exact:true})).not.toBeVisible();
    await page.getByText("Camera style",{exact:true}).click();
  }
  await cameraSettings();
  await expect(page.getByRole("checkbox",{name:"Show logo",exact:true})).toBeChecked();
  await page.getByRole("checkbox",{name:"Show logo",exact:true}).click();
  await expect(page.getByRole("checkbox",{name:"Show logo",exact:true})).not.toBeChecked();
  await page.reload();
  await cameraSettings();
  await expect(page.getByRole("checkbox",{name:"Show logo",exact:true})).not.toBeChecked();
  await expect(page.getByRole("checkbox",{name:"Confirmed speaker names",exact:true})).toBeChecked();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
  let removeAd=false,adPosts=0;
  const ad={id:"d".repeat(32),start_us:10e6,end_us:40e6,reason:"Synthetic announced promotional break"};
  await page.route(`**/api/jobs/${metadata.id}/ads`,route=>route.fulfill({json:{
    revision:reelJob.revision,candidates:[{...ad,remove:removeAd}]}}));
  await page.route(`**/api/jobs/${metadata.id}/ads/${ad.id}`,route=>{
    removeAd=route.request().postDataJSON().remove;adPosts++;reelJob.revision++;
    return route.fulfill({json:{revision:reelJob.revision,candidates:[{...ad,remove:removeAd}]}});
  });
  await page.goto(origin);
  await page.locator(".library-row").filter({hasText:metadata.title}).locator(".row-primary").click();
  await page.getByRole("button",{name:/^Full episode/}).click();
  const adReview=page.getByRole("region",{name:"Ad review",exact:true});
  await expect(adReview).toBeVisible();
  const remove=adReview.getByRole("checkbox",{name:/^Remove ad/});
  await expect(remove).not.toBeChecked();
  assert.equal(adPosts,0);
  await remove.click();
  await expect.poll(()=>adPosts).toBe(1);
  await expect(remove).toBeChecked();
  await page.reload();
  await expect(remove).toBeChecked();
  await remove.click();
  await expect.poll(()=>adPosts).toBe(2);
  await expect(remove).not.toBeChecked();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth));
  assert.deepEqual(errors,[]);
  await writeFile(resolve(folder,"result.json"),JSON.stringify({capture_followup:capture.tasks[0].kind,
    hosts_matched:metadata.hosts.map(host=>host.name),reload_persisted:true,unknown_abstained:true,
    manual_matching_posts:0,idle_duplicate_tasks:0,synthetic:true},null,2));
});
