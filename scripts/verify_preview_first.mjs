import {createRequire} from "node:module";
const require=createRequire(new URL("../web/package.json",import.meta.url));
const {chromium,expect}=require("@playwright/test");
const browser=await chromium.launch();
const page=await browser.newPage({viewport:{width:1440,height:1100}});
const errors=[];
page.on("pageerror",error=>errors.push(error.message));
const feed="https://example.org/preview-fixture/feed";
const person={id:"c".repeat(32),name:"Ari",portrait:"d".repeat(64)+".png",rights_confirmed:true};
const profile={feed,revision:1,rights_confirmed:true,people:[person],brand:null,visual:null};
const episode={feed,guid:"synthetic-ui-only",title:"Synthetic preview fixture",show:"Fixture podcast",
  description:"Not a user recording",date:"Fri, 27 Nov 2026 10:00:00 GMT",url:"https://example.org/fixture.mp3",
  enclosures:[{url:"https://example.org/fixture.mp3",type:"audio/mpeg",length:"1000"}]};
let job;
let selections=0, mappings=0, saves=0, batches=0;
const reply=(route,data)=>route.fulfill({contentType:"application/json",body:JSON.stringify(data)});
await page.route("**/api/**",async route=>{
  const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();
  if(path==="/api/status")return reply(route,{model_ready:true,speaker_model_ready:true,error:"",tools:{},free_gib:100});
  if(path==="/api/feed")return reply(route,{show:"Fixture podcast",
    episodes:[episode,{...episode,guid:"synthetic-two",title:"Synthetic second fixture"}],artwork:""});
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
    job={id:"a".repeat(32),title:episode.title,episode,revision:0,transcript_revision:0,language:"en",
      stage:"Editable",source:"fixture.audio",duration_us:80e6,
      brand:{show:episode.show,accent:"#83e6c2",logo:""},clips:[],artifacts:[],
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
  if(path.endsWith("/sample-window"))return reply(route,{start_us:2e6,end_us:12e6});
  if(path.endsWith("/cover-colors"))return reply(route,{colors:[],image:"",message:"Synthetic fixture: no cover"});
  if(path.endsWith("/people/assign")){
    expect(request.postDataJSON().person_id).toBe(person.id);mappings++;
    job={...job,revision:job.revision+1,speakers:[{...job.speakers[0],name:"Ari",confirmed:true,
      person_id:person.id,portrait:person.portrait,portrait_confirmed:true}]};
    return reply(route,job);
  }
  if(path===`/api/jobs/${job?.id}`){
    if(method==="PATCH"){
      const body=request.postDataJSON();
      expect(body.cues[0].start_us).toBe(2e6);expect(body.cues[0].end_us).toBe(70e6);
      job={...job,...body,revision:job.revision+1};saves++;
    }
    return reply(route,job);
  }
  if(path.endsWith("/portrait"))return route.fulfill({contentType:"image/png",
    body:Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=","base64")});
  return reply(route,{});
});
try {
  await page.goto(process.argv[2]||"http://127.0.0.1:8792");
  await page.getByLabel("RSS feed",{exact:true}).fill(feed);
  await page.getByRole("button",{name:"Load episode list",exact:true}).click();
  await expect(page.getByRole("checkbox",{name:`Select ${episode.title}`,exact:true})).toBeVisible();
  await page.getByRole("checkbox",{name:`Select ${episode.title}`,exact:true}).check();
  await page.getByRole("button",{name:"Start preview",exact:true}).click();
  await expect(page.getByRole("heading",{name:"Your video preview",exact:true})).toBeVisible();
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
  expect(errors).toEqual([]);
  console.log("Warm flow: load feed, select episode, Start preview, map person while encoding (4 actions). Script hidden, editable with timing/IDs preserved; multiselect queues local batch, no upload.");
} catch(error) {
  console.error("Browser errors:",errors);
  console.error((await page.locator("body").innerText()).slice(0,6000));
  throw error;
} finally {await browser.close();}
