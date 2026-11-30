import {createRequire} from "node:module";
import {mkdirSync,readFileSync} from "node:fs";
import {resolve} from "node:path";
const require=createRequire(new URL("../web/package.json",import.meta.url));
const {chromium,expect}=require("@playwright/test");
const browser=await chromium.launch();
const page=await browser.newPage({viewport:{width:1440,height:1100}});
const errors=[];
const output=resolve(".rss2vid","preview-first-ui");
mkdirSync(output,{recursive:true});
page.on("pageerror",error=>errors.push(error.message));
async function productName(state) {
  await expect(page).toHaveTitle("RSS2Vid Studio");
  for(const width of [1440,320]) {
    await page.setViewportSize({width,height:1100});
    await page.evaluate(()=>window.scrollTo(0,0));
    const name=page.locator(".wordmark strong");
    await expect(name).toHaveText("RSS2Vid Studio");
    await expect(name).toBeVisible();
    const box=await name.boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x+box.width).toBeLessThanOrEqual(width);
    await page.screenshot({path:resolve(output,`${state}-${width}.png`)});
  }
  await page.setViewportSize({width:1440,height:1100});
}
const feed="https://example.org/preview-fixture/feed";
const person={id:"c".repeat(32),name:"Ari",portrait:"d".repeat(64)+".png",rights_confirmed:true};
const profile={feed,revision:1,rights_confirmed:true,people:[person],brand:null,visual:null};
const episode={feed,guid:"synthetic-ui-only",title:"Synthetic preview fixture",show:"Fixture podcast",
  description:"Not a user recording",date:"Fri, 27 Nov 2026 10:00:00 GMT",url:"https://example.org/fixture.mp3",
  enclosures:[{url:"https://example.org/fixture.mp3",type:"audio/mpeg",length:"1000"}]};
let numbering={revision:0,offset:2,example_base:45};
Object.assign(episode,{episode_number:47,local_episode_number:45,episode_number_source:"local",
  publication_date:"2026-11-28",episode_header:"Episode 47 · Nov 28, 2026"});
let job;
let selections=0, mappings=0, saves=0, batches=0;
let previewRequests=0;
const requestedVideos=[];
const encoded=process.argv[3]?JSON.parse(readFileSync(process.argv[3],"utf8")).encoded_windows.find(
  item=>item.preset==="studio_ring" && !item.vertical && item.preview && item.people===3):undefined;
const previous=new Map();
const reply=(route,data)=>route.fulfill({contentType:"application/json",body:JSON.stringify(data)});
await page.route("**/api/**",async route=>{
  const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();
  if(path==="/api/status")return reply(route,{model_ready:true,speaker_model_ready:true,error:"",tools:{},free_gib:100});
  if(path==="/api/feed")return reply(route,{show:"Fixture podcast",numbering,
    episodes:[episode,{...episode,guid:"synthetic-two",title:"Synthetic second fixture"}],artwork:""});
  if(path==="/api/show-numbering"){
    const body=request.postDataJSON();
    expect(body.revision).toBe(numbering.revision);
    numbering={...numbering,offset:body.offset,revision:numbering.revision+1};
    Object.assign(episode,{episode_number:45+body.offset,
      episode_header:`Episode ${45+body.offset} · Nov 28, 2026`});
    if(job)job={...job,episode:{...episode},numbering,preview_key:`offset-${body.offset}`,
      artifacts:job.artifacts.map(artifact=>({...artifact,stale:true}))};
    return reply(route,numbering);
  }
  if(path==="/api/show-profile")return reply(route,profile);
  if(path==="/api/batch"){
    if(method==="POST"){
      const body=request.postDataJSON();expect(body.episodes).toHaveLength(2);
      expect(body.rights_confirmed).toBe(true);expect(body.language).toBe("en");batches++;
    }
    return reply(route,{feeds:[],items:[]});
  }
  if(path==="/api/youtube/status")return reply(route,{configured:false,channel:null,message:"Fixture: no account configured"});
  if(path==="/api/jobs" && method==="GET")return reply(route,job?[job]:[]);
  if(path==="/api/jobs" && method==="POST"){
    const body=request.postDataJSON();
    expect(body.prepare).toBe(true);
    selections++;
    job={id:"a".repeat(32),title:episode.title,episode,numbering,revision:0,transcript_revision:0,language:"en",
      stage:"Editable",source:"fixture.audio",duration_us:80e6,
      brand:{show:episode.show,accent:"#83e6c2",logo:"d".repeat(64)+".png"},icon_mode:"auto",clips:[],artifacts:[],
      tasks:[{id:"fixture-task",kind:"workflow",status:"running",progress:.8,message:"Rendering first preview",cancel:0}],
      cues:[{id:"f".repeat(32),start_us:2e6,end_us:70e6,text:"The original script paragraph.",speaker:"Speaker 1",
        speaker_id:"b".repeat(32),confirmed:false,warning:""}],
      speakers:[{id:"b".repeat(32),label:"Speaker 1",name:"",confirmed:false}],
      speaker_summaries:[{id:"b".repeat(32),label:"Speaker 1",name:"",confirmed:false,total_us:68e6,
        turn_count:1,samples:[{turn_id:"e".repeat(32),start_us:2e6,end_us:5e6,overlap:false}]}],
      visual:{preset:"studio_ring",background:"#101d27",accent:"#83e6c2",caption_size:"standard",
        effect:"soft_rim",waveform:true,featured:[]},show_branding:"show",show_profile:profile,
      workflow:{phase:"preview",auto_preview:true},
      audio_settings:{show_key:feed,show_revision:0,show_mode:"original",episode_mode:"inherit",effective_mode:"original"}};
    return reply(route,job);
  }
  if(path.endsWith("/preview") && method==="POST"){
    expect(request.postDataJSON().revision).toBe(job.revision);
    previewRequests++;
    return reply(route,job);
  }
  if(path.startsWith("/api/artifacts/") && path.endsWith("/video.mp4")){
    requestedVideos.push(path);
    expect(path).not.toContain("stale");
    return encoded?route.fulfill({contentType:"video/mp4",body:readFileSync(encoded.video)}):reply(route,{});
  }
  if(path.startsWith("/api/artifacts/") && path.endsWith("/preview.png") && encoded)
    return route.fulfill({contentType:"image/png",body:readFileSync(encoded.frame)});
  if(path.endsWith("/sample-window"))return reply(route,{start_us:2e6,end_us:12e6});
  if(path.endsWith("/cover-colors"))return reply(route,{colors:[],image:"",message:"Synthetic fixture: no cover"});
  if(path.endsWith("/people/assign")){
    const body=request.postDataJSON(),target=profile.people.find(person=>person.id===body.person_id);
    previous.set(body.speaker_id,structuredClone(job.speakers.find(group=>group.id===body.speaker_id)));
    mappings++;
    job={...job,revision:job.revision+1,voice_undo:[body.speaker_id],
      speakers:job.speakers.map(group=>group.id!==body.speaker_id?group:target?
        {...group,name:target.name,confirmed:true,person_id:target.id,portrait:target.portrait,portrait_confirmed:true}:
        {...group,person_id:"",portrait:"",portrait_confirmed:false})};
    return reply(route,job);
  }
  if(path.endsWith("/people/undo")){
    const body=request.postDataJSON(),prior=previous.get(body.speaker_id);
    expect(prior).toBeTruthy();
    job={...job,revision:job.revision+1,speakers:job.speakers.map(group=>group.id===body.speaker_id?prior:group)};
    return reply(route,job);
  }
  if(path===`/api/jobs/${job?.id}`){
    if(method==="PATCH"){
      const body=request.postDataJSON();
      expect(body.cues[0].start_us).toBe(2e6);expect(body.cues[0].end_us).toBe(70e6);
      job={...job,...body,revision:job.revision+1};saves++;
      if(job.artifacts.length){
        job.preview_key="latest-edited-key";
        job.artifacts=job.artifacts.map(item=>({...item,stale:true}));
        job.workflow={...job.workflow,preview_pending:true};
      }
    }
    return reply(route,job);
  }
  if(path.endsWith("/portrait"))return route.fulfill({contentType:"image/png",
    body:Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=","base64")});
  return reply(route,{});
});
try {
  await page.goto(process.argv[2]||"http://127.0.0.1:8792");
  await productName("feed");
  await page.getByLabel("RSS feed",{exact:true}).fill(feed);
  await page.getByRole("button",{name:"Load episode list",exact:true}).click();
  await expect(page.getByRole("checkbox",{name:`Select ${episode.title}`,exact:true})).toBeVisible();
  const feedNumbering=page.locator(".feed .numbering-settings");
  await feedNumbering.locator("summary").click();
  await expect(feedNumbering).toContainText("45 + 2 = 47");
  await feedNumbering.getByLabel("Local counting offset").fill("0");
  await feedNumbering.getByRole("button",{name:"Save show offset",exact:true}).click();
  await expect(page.locator(".episode-choice").first()).toContainText("Episode 45 · Nov 28, 2026");
  await feedNumbering.getByLabel("Local counting offset").fill("2");
  await feedNumbering.getByRole("button",{name:"Save show offset",exact:true}).click();
  await expect(page.locator(".episode-choice").first()).toContainText("Episode 47 · Nov 28, 2026");
  await feedNumbering.locator("summary").click();
  await page.getByRole("checkbox",{name:`Select ${episode.title}`,exact:true}).check();
  await page.getByRole("button",{name:"Start preview",exact:true}).click();
  await expect(page.getByRole("heading",{name:"Your video preview",exact:true})).toBeVisible();
  await productName("episode");
  await expect(page.getByRole("button",{name:"Assign Ari to Speaker 1",exact:true})).toBeEnabled();
  await expect(page.getByLabel("Script paragraph 1", {exact:true})).not.toBeVisible();
  await expect(page.getByText("Transcribe locally",{exact:true})).not.toBeVisible();
  await expect(page.getByText("Add cue",{exact:true})).not.toBeVisible();
  await page.getByRole("button",{name:"Assign Ari to Speaker 1",exact:true}).click();
  await expect(page.getByText("Ari", {exact:true}).first()).toBeVisible();
  await page.getByText("Edit script", {exact:true}).click();
  await page.getByLabel("Script paragraph 1", {exact:true}).fill("An edited script paragraph.");
  await expect.poll(()=>saves).toBe(1);
  expect(job.cues[0].id).toBe("f".repeat(32));
  expect(job.cues[0].speaker_id).toBe("b".repeat(32));
  expect(selections).toBe(1);expect(mappings).toBe(1);
  await page.getByRole("checkbox",{name:"Select Synthetic second fixture",exact:true}).check();
  await page.getByRole("button",{name:"Queue local batch",exact:true}).click();
  await expect.poll(()=>batches).toBe(1);
  expect(job.brand.logo).toBeTruthy();expect(job.icon_mode).toBe("auto");
  job.tasks=[];
  Object.assign(person,{name:"Dr. Thomas Davidoff"});
  profile.people.push({id:"1".repeat(32),name:"Arman",portrait:person.portrait,rights_confirmed:true},
    {id:"2".repeat(32),name:"Akhil",portrait:person.portrait,rights_confirmed:true});
  job={...job,revision:job.revision+1,speakers:["b","3","4","6"].map((id,index)=>{
    const saved=profile.people[[0,0,1,2][index]];
    return {id:id.repeat(32),label:`Speaker ${[1,3,4,6][index]}`,name:saved.name,person_id:saved.id,
      portrait:saved.portrait,confirmed:true,portrait_confirmed:true};
  })};
  job.speaker_summaries=job.speakers.map(group=>({...group,total_us:90e6,turn_count:1,samples:[
    {turn_id:"e".repeat(32),start_us:2e6,end_us:5e6,overlap:false}]}));
  job.visual.featured=["b".repeat(32),"4".repeat(32),"3".repeat(32)];
  const guest=page.getByRole("region",{name:"Matched person Dr. Thomas Davidoff",exact:true});
  const host=page.getByRole("region",{name:"Matched person Arman",exact:true});
  await expect(guest).toHaveCount(1);
  await expect(guest.getByText("2 voice fragments / one person",{exact:true})).toBeVisible();
  await expect(page.getByRole("region",{name:"Matched person Akhil",exact:true})).toBeVisible();
  await expect(guest.getByRole("button",{name:"Listen to Speaker 3",exact:true})).toBeEnabled();
  await page.getByLabel("Person for Speaker 3",{exact:true}).selectOption(profile.people[1].id);
  await expect(host.getByText("2 voice fragments / one person",{exact:true})).toBeVisible();
  await page.getByLabel("Person for Speaker 3",{exact:true}).selectOption("");
  await expect(page.getByRole("button",{name:"Assign Dr. Thomas Davidoff to Speaker 3",exact:true})).toHaveText("Group with Dr. Thomas Davidoff");
  await page.getByRole("button",{name:"Undo last assignment for Speaker 3",exact:true}).click();
  await expect(host.getByText("2 voice fragments / one person",{exact:true})).toBeVisible();
  await page.getByLabel("Person for Speaker 3",{exact:true}).selectOption("");
  job={...job,revision:job.revision+1,voice_matching:{enabled:true,references:[],cached_groups:1,suggestions:[
    {speaker_id:"3".repeat(32),person_id:person.id,name:person.name,similarity:.8,margin:.3,recurring_host:false}]}};
  const confirm=page.getByRole("button",{name:"Confirm suggested Dr. Thomas Davidoff for Speaker 3",exact:true});
  await expect(confirm).toBeVisible();
  expect(job.speakers[1].person_id).toBe("");
  await confirm.click();
  await expect(guest.getByText("2 voice fragments / one person",{exact:true})).toBeVisible();
  job={...job,preview_key:encoded?.key || "latest-three-key",tasks:[
    {id:"new-render",kind:"render",status:"running",progress:.5,message:"Latest preview",cancel:0}],
    workflow:{phase:"preview",auto_preview:true,preview_pending:false},
    artifacts:[{id:"stale-two-person",key:"old-key",stale:true,sample:true,decision:"needs review",
      snapshot:{title:job.title,output_id:"episode",start_us:0,end_us:10e6}},
      {id:"wrong-window",key:"different-key",stale:false,sample:true,decision:"needs review",
        snapshot:{title:job.title,output_id:"episode",start_us:40e6,end_us:50e6}}]};
  job.visual.featured=["b".repeat(32),"4".repeat(32),""];
  const preview=page.getByRole("region",{name:"Video preview",exact:true});
  await expect(preview.getByText("Preparing your latest speech-first preview.",{exact:true})).toBeVisible();
  await expect(preview.locator("video")).toHaveCount(0);
  job={...job,tasks:[],artifacts:[{id:"current-three-person",key:job.preview_key,stale:false,
    sample:true,decision:"needs review",snapshot:{title:job.title,output_id:"episode",start_us:0,end_us:2e6}}]};
  await expect(preview.locator("video")).toHaveAttribute("src","/api/artifacts/current-three-person/video.mp4");
  if(encoded)await expect.poll(()=>preview.locator("video").evaluate(video=>video.videoWidth)).toBe(960);
  await page.screenshot({path:resolve(output,"three-person-current-player.png")});
  await page.getByLabel("Script paragraph 1",{exact:true}).fill("Newest locally edited paragraph.");
  await expect(preview.locator("video")).toHaveCount(0);
  await expect.poll(()=>saves).toBe(2);
  await expect(preview.getByText("Preparing your latest speech-first preview.",{exact:true})).toBeVisible();
  const beforeReload=previewRequests;
  await page.reload();
  await page.locator(".projects button").filter({hasText:episode.title}).click();
  await expect.poll(()=>previewRequests).toBe(beforeReload+1);
  await expect(preview.locator("video")).toHaveCount(0);
  await expect(page.getByRole("region",{name:"Matched person Akhil",exact:true})).toBeVisible();
  job={...job,tasks:[{id:"new-render",kind:"render",status:"failed",progress:0,
    message:"Synthetic encoder failure: no stale player.",cancel:0}],
    workflow:{...job.workflow,preview_pending:false}};
  await expect(preview.getByRole("alert")).toHaveText("Synthetic encoder failure: no stale player.");
  await expect(preview.locator("video")).toHaveCount(0);
  await preview.getByRole("button",{name:"Retry short preview",exact:true}).click();
  await expect.poll(()=>previewRequests).toBe(beforeReload+2);
  await page.getByText("Fine tune look, audio, clips and review",{exact:true}).click();
  await expect(page.getByRole("checkbox",{name:/Main speaker in video|Not a main speaker/})).toHaveCount(0);
  await expect(page.getByText("This confirmed photo appears automatically in the video. Remove the portrait below for no photo.",
    {exact:true}).first()).toBeVisible();
  job={...job,tasks:[],artifacts:[{id:"current-offset-review",key:job.preview_key,stale:false,
    sample:true,decision:"pending",snapshot:{title:job.title,output_id:"episode",start_us:2e6,end_us:12e6}}],
    workflow:{...job.workflow,preview_pending:false}};
  await expect(preview.locator("video")).toHaveCount(1);
  const jobNumbering=page.locator(".episode-header .numbering-settings");
  await jobNumbering.locator("summary").click();
  await jobNumbering.getByLabel("Local counting offset").fill("0");
  await jobNumbering.getByRole("button",{name:"Save show offset",exact:true}).click();
  await expect(page.locator(".episode-header")).toContainText("Episode 45 · Nov 28, 2026");
  await expect(preview.locator("video")).toHaveCount(0);
  await page.reload();
  await page.locator(".projects button").filter({hasText:episode.title}).click();
  await expect(page.locator(".episode-header")).toContainText("Episode 45 · Nov 28, 2026");
  await page.locator(".episode-header .numbering-settings summary").click();
  await expect(page.locator(".episode-header").getByLabel("Local counting offset")).toHaveValue("0");
  expect(requestedVideos.some(path=>path.includes("stale"))).toBe(false);
  expect(errors).toEqual([]);
  console.log("Warm flow, portrait grouping, automatic icon, latest-only player and retry passed. Optional show offset changes picker and episode metadata, preserves zero on reload, and hides obsolete media. "+(encoded?"Actual encoded three-person sample loaded in the primary player.":"No encoded fixture supplied.")+" No upload.");
} catch(error) {
  console.error("Browser errors:",errors);
  console.error((await page.locator("body").innerText()).slice(0,6000));
  throw error;
} finally {await browser.close();}
