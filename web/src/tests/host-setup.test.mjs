// Only intercepted synthetic metadata and compiled assets; no service or audio.
import assert from "node:assert/strict";
import {mkdir} from "node:fs/promises";
import {resolve} from "node:path";
import {test} from "node:test";
import {fileURLToPath} from "node:url";
import {chromium,expect} from "@playwright/test";

const feed="https://podcast.invalid/hosts",jobId="a".repeat(32);
async function fixture(t,{missing=false,narrow=false,ready=false,preparing=false}={}){
  const browser=await chromium.launch();t.after(()=>browser.close());
  const page=await browser.newPage(),mutations=[],errors=[];
  page.on("pageerror",error=>errors.push(error.message));
  const people=["Host One","Host Two","Former Guest One","Former Guest Two"].map((name,i)=>({
    id:String(i+1).repeat(32),name,recurring_host:i<2,portrait:"synthetic.png",rights_confirmed:true}));
  const state={ready,preparing,granted:!narrow,failed:false,removed:false,compared:false};
  const profile=()=>({feed,revision:7,people,voice_matching_enabled:true,
    auto_reuse_hosts_enabled:state.granted,host_fingerprint_consent:state.granted});
  const setup=()=>({feed,revision:7,enabled:true,auto_reuse_hosts_enabled:state.granted,
    recognition_enabled:state.granted,host_fingerprint_consent:state.granted,consent_required:!state.granted,
    setup_complete:state.ready&&!state.removed,hosts:people.slice(0,2).map((person,i)=>({
      person_id:person.id,name:person.name,auto_capture_suppressed:i===0&&state.removed,
      status:state.preparing?"initializing":missing?"missing_clean_evidence":
        state.ready&&!state.removed?"ready":"setup_required",
      reason:missing?"Waiting for confirmed speech":"Known speech will be learned automatically.",
      usable_reference_count:state.ready&&!(i===0&&state.removed)?1:0,candidate_count:missing?0:3,
      candidates:missing?[]:[{person_id:person.id,job_id:jobId,
        speaker_id:String(i+5).repeat(32),revision:3,title:"Synthetic conversation"}],
      references:i===0&&!state.removed?[{id:"f".repeat(32),title:"Earlier synthetic conversation",seconds:8,
        usable:state.ready,reason:"source_changed"}]:[]}))});
  const job=()=>({id:jobId,revision:3,voice_matching:{comparison:{
    eligible_groups:state.compared?0:3,references_ready:state.ready,group_limit:32,task_id:null,
    status:state.compared?"complete":state.ready?"eligible":"setup_required"}}});
  await page.route("**/*",async route=>{
    const request=route.request(),url=new URL(request.url()),method=request.method();
    if(url.origin==="http://studio.invalid"&&(url.pathname==="/"||/^\/assets\/[\w.-]+$/.test(url.pathname))){
      const dist=process.env.HOST_UI_DIST?resolve(process.env.HOST_UI_DIST):
        fileURLToPath(new URL("../../dist",import.meta.url));
      return route.fulfill({path:resolve(dist,`.${url.pathname==="/"?"/index.html":url.pathname}`)});
    }
    const path=url.pathname.slice(4),json=data=>route.fulfill({json:data});
    const body=method==="GET"?undefined:request.postDataJSON();
    if(body)mutations.push({path,method,body});
    if(path==="/status")return json({model_ready:true,speaker_model_ready:true});
    if(path==="/library")return json({shows:[{feed,title:"Synthetic show"}],episodes:[
      {feed,identity:"episode-a",job_id:jobId,title:"Older unresolved interview",status:"held",duration_us:600e6,enclosures:[]}],counts:{}});
    if(path==="/library/artwork/resolve")return json({has_artwork:false,artwork_notice:""});
    if(path==="/library/people")return json(profile());
    if(path==="/shows/hosts/setup"&&method==="GET")return json(setup());
    if(path==="/shows/hosts/recognition"&&method==="POST"){
      if(state.failed)return route.fulfill({status:409,json:{detail:"Podcast permissions changed; reload recognition."}});
      assert.deepEqual(Object.keys(body).sort(),["enabled","feed","restore_hosts","revision"]);
      assert.equal(body.feed,feed);assert.equal(body.revision,7);
      state.granted=body.enabled;state.preparing=body.enabled;
      if(body.restore_hosts.includes(people[0].id))state.removed=false;
      return json({...setup(),task_ids:body.enabled?["synthetic-task"]:[],status:body.enabled?"queued":"disabled"});
    }
    if(path===`/shows/hosts/references/${"f".repeat(32)}`&&method==="DELETE"){
      assert.deepEqual(body,{feed,revision:7});state.removed=true;return json(setup());
    }
    if(path===`/jobs/${jobId}`)return json(job());
    if(path===`/jobs/${jobId}/hosts/compare`){
      assert.deepEqual(body,{revision:3});state.compared=true;return json({task_id:null,status:"complete"});
    }
    if(path.includes("/portrait"))return route.fulfill({contentType:"image/svg+xml",
      body:'<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96"><rect width="96" height="96" rx="48" fill="#466a91"/><circle cx="48" cy="33" r="17" fill="#e2ecf6"/><path d="M17 86a31 31 0 0162 0" fill="#e2ecf6"/></svg>'});
    errors.push(`${method} ${url.pathname}`);return route.fulfill({status:404,json:{detail:"Unexpected synthetic request"}});
  });
  async function open(){await page.goto("http://studio.invalid");await page.getByRole("button",{name:"People",exact:true}).click();
    await expect(page.getByRole("heading",{name:"People",exact:true})).toBeVisible();}
  await open();
  return {page,state,mutations,errors,open};
}

test("compact People has one explicit permission, hidden forms and no sample-selection ceremony",async t=>{
  const {page,state,mutations,errors,open}=await fixture(t,{narrow:true});
  const permission=page.getByRole("checkbox",{name:"Recognize hosts automatically",exact:true});
  await expect(permission).not.toBeChecked();
  await expect(page.getByRole("checkbox")).toHaveCount(1);
  await expect(page.getByRole("button",{name:"Add person",exact:true})).toHaveCount(1);
  await expect(page.getByLabel("Name",{exact:true})).toHaveCount(0);
  await expect(page.getByText("Former Guest One",{exact:true})).not.toBeVisible();
  const panel=page.locator("section.panel").filter({has:page.getByRole("heading",{name:"People",exact:true})});
  await expect(panel.getByRole("combobox")).toHaveCount(0);
  await expect(panel.getByRole("button",{name:/Remove|Forget|Refresh/})).toHaveCount(0);
  assert.equal(mutations.filter(call=>call.path.startsWith("/shows/hosts")).length,0);
  await permission.focus();await page.keyboard.press("Tab");
  await expect(page.getByRole("button",{name:"Edit Host One",exact:true})).toBeFocused();
  await permission.click();
  await expect(page.getByText("Preparing voice…",{exact:true})).toHaveCount(2);
  state.preparing=false;state.ready=true;
  await expect(page.getByText("Voice ready",{exact:true})).toHaveCount(2);
  for(let i=0;i<2;i++){await open();await expect(permission).toBeChecked();}
  assert.equal(mutations.filter(call=>call.path==="/shows/hosts/recognition").length,1);
  await page.getByRole("button",{name:"Add person",exact:true}).click();
  await expect(page.getByLabel("Name",{exact:true})).toBeFocused();
  await page.getByRole("button",{name:"Add person",exact:true}).click();
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  await page.getByText("Guests (2)",{exact:true}).click();
  await expect(page.getByText("Former Guest One",{exact:true})).toBeVisible();
  assert.deepEqual(errors,[]);
});

test("forget and restore are contextual; older selected comparisons never queue on browse",async t=>{
  const {page,mutations,errors,open}=await fixture(t,{ready:true});
  await page.getByText("Advanced",{exact:true}).click();
  await page.getByLabel("Older prepared episode",{exact:true}).selectOption(jobId);
  await page.getByRole("button",{name:"Match hosts in this episode",exact:true}).click();
  await expect(page.getByText("Known hosts checked. Uncertain voices still need review.",{exact:true})).toBeVisible();
  assert.equal(mutations.filter(call=>call.path.endsWith("/hosts/compare")).length,1);
  await page.getByRole("button",{name:"Edit Host One",exact:true}).click();
  await page.getByText("Voice details",{exact:true}).click();
  await page.getByRole("button",{name:"Forget this voice example",exact:true}).click();
  await expect(page.getByText("Voice learning paused",{exact:true})).toBeVisible();
  await open();
  assert.equal(mutations.filter(call=>call.path==="/shows/hosts/recognition").length,0);
  await page.getByRole("button",{name:"Edit Host One",exact:true}).click();
  await page.getByText("Voice details",{exact:true}).click();
  await page.getByRole("button",{name:"Try known speech for Host One",exact:true}).click();
  assert.deepEqual(mutations.at(-1).body.restore_hosts,["1".repeat(32)]);
  assert.equal(mutations.filter(call=>call.method==="DELETE").length,1);
  assert.deepEqual(errors,[]);
});

test("missing speech, already queued work and stale permission are clear without auto mutations",async t=>{
  const missing=await fixture(t,{missing:true});
  await expect(missing.page.getByText("Waiting for confirmed speech",{exact:true})).toHaveCount(2);
  assert.equal(missing.mutations.filter(call=>call.path.startsWith("/shows/hosts")).length,0);
  const preparing=await fixture(t,{preparing:true});
  await expect(preparing.page.getByText("Preparing voice…",{exact:true})).toHaveCount(2);
  await preparing.open();
  assert.equal(preparing.mutations.filter(call=>call.path.startsWith("/shows/hosts")).length,0);
  const stale=await fixture(t,{narrow:true});stale.state.failed=true;
  await stale.page.getByRole("checkbox",{name:"Recognize hosts automatically",exact:true}).click();
  await expect(stale.page.getByRole("alert")).toContainText("Podcast permissions changed");
  await expect(stale.page.getByRole("checkbox",{name:"Recognize hosts automatically",exact:true})).not.toBeChecked();
  assert.deepEqual([...missing.errors,...preparing.errors,...stale.errors],[]);
});

test("synthetic People visual evidence at desktop and mobile",async t=>{
  const {page,errors}=await fixture(t,{preparing:true});
  const folder=resolve("../.pytest_cache/host-ui");await mkdir(folder,{recursive:true});
  const version=process.env.HOST_UI_DIST?"before":"after";
  await page.screenshot({path:resolve(folder,`${version}-desktop.png`),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  await page.screenshot({path:resolve(folder,`${version}-mobile.png`),fullPage:true});
  if(!process.env.HOST_UI_DIST)
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  assert.deepEqual(errors,[]);
});
