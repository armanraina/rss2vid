// After `npm --prefix web run build`, run `node --test web/src/tests/audio-source.test.mjs`.
// All requests (including static assets) are intercepted. No server, picker or user media is used.
import assert from "node:assert/strict";
import {test} from "node:test";
import {fileURLToPath} from "node:url";
import {chromium,expect} from "@playwright/test";

const id="a".repeat(32),hash="b".repeat(64),feed="https://podcast.invalid/feed";
const feedTrack={name:"feed.mp3",duration_us:600e6},localTrack={name:"Studio mix.wav",duration_us:575e6};
const base=`/jobs/${id}`,source=`${base}/audio-source`;

async function fixture(t,{existing=false,damaged=false,hosts=false,permission=true,exhausted=false}={}){
  const browser=await chromium.launch();
  t.after(()=>browser.close());
  const page=await browser.newPage(),mutations=[],unexpected=[];
  page.on("pageerror",error=>unexpected.push(error.message));
  const row={feed,identity:"episode-a",title:"Synthetic episode",episode_header:"Episode 1",duration_us:600e6,
    status:"new",enclosures:[],job_id:existing?id:null};
  const state={revision:1,mode:damaged?"local":"feed",issue:damaged?"The managed copy is damaged.":null,
    imported:damaged,cancel:false,conflict:false,savedMissing:false,batch:null,title:row.title,
    voiceHeld:hosts,recognized:false};
  const people=["Host One","Host Two","Former Guest"].map((name,i)=>({
    id:String(i+1).repeat(32),name,recurring_host:i<2,portrait:"synthetic.png",rights_confirmed:true}));
  const groups=()=>["Voice 1","Voice 2","Unknown voice"].map((label,i)=>({
    id:String(i+5).repeat(32),label,name:state.recognized&&i<2?people[i].name:"",
    person_id:state.recognized&&i<2?people[i].id:"",portrait:state.recognized&&i<2?"synthetic.png":"",
    portrait_confirmed:state.recognized&&i<2,confirmed:state.recognized&&i<2,
    total_us:120e6,first_us:i*120e6,turn_count:4,samples:[]}));
  const status=()=>({revision:state.revision,mode:state.mode,issue:state.issue,feed:feedTrack,
    current:state.mode==="local"?localTrack:feedTrack,saved:state.imported&&state.mode==="feed"?[{...localTrack,source_hash:hash}]:[]});
  const job=()=>({id,title:state.title,revision:state.revision,transcript_revision:0,language:"en",stage:"New",
    source:state.mode==="local"?"managed.audio":"",source_hash:state.mode==="local"?hash:"",source_issue:state.issue,
    local_audio:state.mode==="local"?{name:localTrack.name}:null,duration_us:status().current.duration_us,
    episode:{title:row.title,feed,url:"https://podcast.invalid/feed.mp3",enclosures:[]},cues:[],clips:[],brand:{},tasks:[],
    audio_settings:{show_key:feed},workflow:{phase:"paused",auto_preview:true},library_item:state.batch,
    ...(state.voiceHeld?{speaker_readiness:{ready:false,unresolved:hosts?groups()
      .filter(group=>!group.confirmed).map(group=>({speaker_id:group.id,reason:"Unknown voice"})):[],
      reasons:[],unclustered_passages:[]}}:{}),
    ...(hosts?{speakers:groups(),speaker_summaries:groups(),show_profile:{people,rights_confirmed:true},
      voice_matching:{mapped_groups:[],suggestions:[],comparison:{eligible_groups:state.recognized?0:3,
        status:state.recognized?"complete":exhausted?"setup_required":"eligible",references_ready:!exhausted}}}:{})});
  await page.route("**/*",async route=>{
    const url=new URL(route.request().url()),path=url.pathname.slice(4),method=route.request().method();
    if(url.origin==="http://studio.invalid"&&(url.pathname==="/"||/^\/assets\/[\w.-]+$/.test(url.pathname))){
      return route.fulfill({path:fileURLToPath(new URL(`../../dist${url.pathname==="/"?"/index.html":url.pathname}`,import.meta.url))});
    }
    const body=method==="GET"?undefined:route.request().postDataJSON();
    if(body)mutations.push({path,body});
    const json=data=>route.fulfill({json:data});
    if(path==="/status")return json({model_ready:true,speaker_model_ready:true});
    if(path==="/library")return json({shows:[{feed,title:"Synthetic show"}],episodes:[row],counts:{}});
    if(path==="/library/people")return json({feed,people:[]});
    if(path==="/shows/hosts/setup")return json({feed,recognition_enabled:permission,
      enabled:permission,auto_reuse_hosts_enabled:permission,host_fingerprint_consent:permission,
      setup_complete:!exhausted,hosts:hosts?people.slice(0,2).map(person=>({
        person_id:person.id,name:person.name,status:exhausted?"missing_clean_evidence":"ready",
        usable_reference_count:exhausted?0:1,candidate_count:3,learning_available:!exhausted,
        initialization:exhausted?{status:"waiting"}:{status:"ready"}})):[]});
    if(path===`${base}/hosts/compare`){
      assert.deepEqual(body,{revision:state.revision});state.recognized=true;
      return json({task_id:null,status:"complete"});
    }
    if(path.endsWith("/portrait"))return route.fulfill({status:204});
    if(path==="/library/artwork/resolve")return json({has_artwork:false,artwork_notice:""});
    if(path==="/library/settings")return json({values:{},sources:{},revision:state.revision});
    if(path==="/library/open-episode")return json({job_id:id});
    if(path===`/library${base}/camera`)return json({state:"ready",source_ready:true,
      recording:{id:"synthetic-camera",name:"Camera.mov",duration_us:550e6},
      alignment:{start_us:0,end_us:550e6,offset_us:0}});
    if(path===`${base}/cover-colors`)return json({colors:[],message:"No cover"});
    if(path===base&&method==="GET")return json(job());
    if(path===base&&method==="PATCH"){state.title=body.title;state.revision++;return json(job());}
    if(path===source)return json(status());
    if(path===`${source}/saved`&&state.savedMissing)return route.fulfill({status:400,json:{detail:"The managed file is missing."}});
    if([`${source}/pick`,`${source}/saved`].includes(path))return json(state.cancel?null:{
      ...localTrack,token:"opaque",same_audio:state.mode==="local",recovers_edits:state.imported});
    if([`${source}/apply`,`${source}/restore`].includes(path)){
      if(state.conflict)return route.fulfill({status:409,json:{detail:"Episode changed. Choose the file again."}});
      state.imported=true;state.mode=path.endsWith("apply")?"local":"feed";state.revision++;state.issue=null;
      return json(status());
    }
    if(path===`${base}/cancel`){state.batch=null;state.voiceHeld=false;return json({});}
    unexpected.push(`${method} ${url.pathname}`);
    return route.fulfill({status:404,json:{detail:"Unexpected fixture request"}});
  });
  await page.goto("http://studio.invalid");
  const button=(name,root=page)=>root.getByRole("button",{name,exact:true});
  await expect(button("Prepare")).toBeVisible();
  await expect(page.locator(".row-meta")).toContainText("10:00");
  await expect(button("Audio source…")).toHaveCount(0);
  await button("Details and actions for Synthetic episode").click();
  await button("Audio source…").click();
  const panel=page.getByRole("region",{name:"Audio source",exact:true});
  await expect(button("Choose local audio…",panel)).toBeVisible();
  assert.deepEqual(mutations.filter(m=>m.path==="/library/open-episode"),
    existing?[]:[{path:"/library/open-episode",body:{feed,identity:row.identity}}]);
  return {page,button,panel,state,mutations,unexpected};
}

test("open without preparing, flush edits, then compare and confirm local, feed and retained audio",async t=>{
  const {page,button,panel,state,mutations,unexpected}=await fixture(t);
  const calls=path=>mutations.filter(m=>m.path===path);
  state.cancel=true;
  await page.getByLabel("Episode title",{exact:true}).fill("Renamed before choosing");
  await button("Choose local audio…").click();
  await expect(button("Choose local audio…")).toBeEnabled();
  assert.deepEqual(calls(`${source}/pick`)[0].body,{revision:2});
  assert.equal(state.title,"Renamed before choosing");
  await expect(button("Confirm use local audio")).toHaveCount(0);
  state.cancel=false;
  await button("Choose local audio…").click();
  await expect(panel).toContainText("feed.mp3 · 10:00");
  await expect(panel).toContainText("Studio mix.wav · 9:35");
  await expect(panel).toContainText("1 GiB");
  assert.equal(calls(`${source}/apply`).length,0);
  await page.getByLabel("Episode title",{exact:true}).fill("Edited after comparison");
  await expect(button("Confirm use local audio")).toBeDisabled();
  await button("Cancel",panel).click();
  await button("Choose local audio…").click();
  const player=await page.locator("audio").elementHandle();
  await button("Confirm use local audio").click();
  await expect(button("Restore feed audio…")).toBeEnabled();
  assert.deepEqual(calls(`${source}/apply`)[0].body,{revision:3,token:"opaque"});
  await expect(page.locator("audio")).toHaveAttribute("src",`/api${base}/source?version=${hash}`);
  assert.equal(await player.evaluate(node=>node.isConnected),false);
  await button("Restore feed audio…").click();
  await expect(panel).toContainText("Restore · Feed audio: feed.mp3 · 10:00");
  assert.equal(calls(`${source}/restore`).length,0);
  await button("Confirm restore feed audio").click();
  await panel.getByText("Previously imported audio (1)").click();
  await button("Review saved audio: Studio mix.wav").click();
  await expect(panel).toContainText("has a saved timeline");
  assert.deepEqual(calls(`${source}/saved`)[0].body,{revision:5,source_hash:hash});
  assert.equal(calls(`${source}/apply`).length,1);
  await button("Confirm use local audio").click();
  await expect(button("Restore feed audio…")).toBeEnabled();
  assert.equal(calls(`${source}/apply`).length,2);
  await page.getByRole("button",{name:/^Camera edition Optional/}).click();
  const camera=page.getByRole("region",{name:"Camera edition"});
  await expect(camera).toContainText("The local track Studio mix.wav is the master audio.");
  await expect(camera.getByRole("heading",{name:"Sync camera to local audio"})).toBeVisible();
  await expect(camera.getByLabel("Camera preview start (local audio seconds)")).toBeVisible();
  await expect(camera).not.toContainText("RSS");
  assert.deepEqual(unexpected,[]);
});

test("existing job opens directly; repair preserves matching bytes and stale confirmations fail safely",async t=>{
  const {page,button,panel,state,mutations,unexpected}=await fixture(t,{existing:true,damaged:true});
  await expect(panel.getByRole("alert")).toHaveText("The managed copy is damaged.");
  await expect(page.getByRole("combobox",{name:"Audio cleanup",exact:true})).toBeVisible();
  state.savedMissing=true;
  await button("Verify managed copy").click();
  await expect(panel).toContainText("The managed file is missing.");
  await button("Choose local audio…").click();
  await expect(panel).toContainText("approvals stay current");
  await expect(panel).toContainText("repair the managed copy");
  state.conflict=true;
  await button("Confirm use local audio").click();
  await expect(panel).toContainText("Episode changed. Choose the file again.");
  await expect(button("Confirm use local audio")).toHaveCount(0);
  state.conflict=false;
  state.savedMissing=false;
  await button("Verify managed copy").click();
  await expect(panel).toContainText("repair the managed copy");
  await expect(panel).toContainText("the original file is not needed");
  assert.deepEqual(mutations.at(-1),{path:`${source}/saved`,body:{revision:1,source_hash:hash}});
  await button("Confirm use local audio").click();
  await expect(panel.getByRole("alert")).toHaveCount(0);
  await expect(button("Verify managed copy")).toHaveCount(0);
  await expect(page.locator("audio")).toHaveAttribute("src",`/api${base}/source?version=${hash}`);
  state.batch={id,status:"queued",origin:"manual"};
  await expect(button("Choose local audio…")).toBeDisabled();
  await expect(button("Restore feed audio…")).toBeDisabled();
  state.batch={id,status:"held",origin:"daily"};state.voiceHeld=true;
  await expect(page.locator(".voice-review-prompt")).toBeVisible();
  await expect(page.getByRole("complementary",{name:"Next episode action",exact:true})).toHaveCount(0);
  assert.equal(mutations.filter(call=>call.path===`${base}/cancel`).length,0);
  await expect(button("Choose local audio…")).toBeDisabled();
  await button("Stop this item's policy and keep it local").click();
  await expect(button("Choose local audio…")).toBeEnabled();
  assert.equal(mutations.filter(call=>call.path===`${base}/cancel`).length,1);
  assert.deepEqual(unexpected,[]);
});

test("held episode offers one deliberate match; confident hosts have names/photos while unknown speech stays for review",async t=>{
  const {page,button,mutations,unexpected}=await fixture(t,{existing:true,hosts:true});
  await expect(button("Match known hosts")).toBeVisible();
  assert.equal(mutations.filter(call=>call.path.endsWith("/hosts/compare")).length,0);
  await button("Match known hosts").click();
  for(const name of ["Host One","Host Two"]){
    const person=page.getByRole("group",{name:`Matched person ${name}`,exact:true});
    await expect(person).toBeVisible();
    await expect(person.locator("summary img")).toHaveCount(1);
    await expect(person.getByRole("button",{name:"Listen",exact:true})).toHaveCount(0);
    await expect(page.getByRole("button",{name:new RegExp(`Confirm.*${name}`)})).toHaveCount(0);
  }
  await expect(page.getByRole("region",{name:"Unmatched Unknown voice",exact:true})).toBeVisible();
  await expect(page.getByText("Only uncertain or unknown voices need manual review.",{exact:true})).toBeVisible();
  assert.equal(mutations.filter(call=>call.path.endsWith("/hosts/compare")).length,1);
  assert.equal(mutations.filter(call=>call.path.endsWith("/people/assign")).length,0);
  assert.deepEqual(unexpected,[]);
  const off=await fixture(t,{existing:true,hosts:true,permission:false});
  await expect(off.page.getByText(/Enable “Recognize hosts automatically” once in People/)).toBeVisible();
  await expect(off.button("Match known hosts")).toHaveCount(0);
  assert.equal(off.mutations.filter(call=>call.path.includes("/hosts/")).length,0);
  assert.deepEqual(off.unexpected,[]);
  const waiting=await fixture(t,{existing:true,hosts:true,exhausted:true});
  await expect(waiting.page.getByText(/Waiting for confirmed host speech/)).toBeVisible();
  await expect(waiting.button("Match known hosts")).toHaveCount(0);
  assert.equal(waiting.mutations.filter(call=>call.path.includes("/hosts/")).length,0);
  assert.deepEqual(waiting.unexpected,[]);
});
