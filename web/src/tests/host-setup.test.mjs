// Uses only intercepted synthetic metadata and the compiled UI; no local service or audio.
import assert from "node:assert/strict";
import {test} from "node:test";
import {fileURLToPath} from "node:url";
import {chromium,expect} from "@playwright/test";

const feed="https://podcast.invalid/hosts",jobId="a".repeat(32);
async function fixture(t,{missing=false}={}){
  const browser=await chromium.launch();t.after(()=>browser.close());
  const page=await browser.newPage(),mutations=[],errors=[];
  page.on("pageerror",error=>errors.push(error.message));
  const people=["Host One","Host Two","Former Guest One","Former Guest Two"].map((name,i)=>({
    id:String(i+1).repeat(32),name,recurring_host:i<2,portrait:"synthetic.png",rights_confirmed:true}));
  const state={ready:false,failed:false,removed:false,compared:false};
  const profile=()=>({feed,revision:7,people,voice_matching_enabled:true,auto_reuse_hosts_enabled:true});
  const setup=()=>({feed,revision:7,enabled:true,auto_reuse_hosts_enabled:true,consent_required:!state.ready,
    setup_complete:state.ready&&!state.removed,host_fingerprint_consent:state.ready,hosts:people.slice(0,2).map((person,i)=>({
      person_id:person.id,name:person.name,status:missing?"missing_clean_evidence":
        state.ready&&!state.removed?"ready":"setup_required",
      reason:missing?"One clean, confirmed voice example is needed.":i===0?"Saved source changed.":"No saved voice example.",
      usable_reference_count:state.ready&&!state.removed?1:0,
      candidates:missing||state.removed?[]:[{person_id:person.id,job_id:jobId,
        speaker_id:String(i+5).repeat(32),revision:3,title:"Confirmed synthetic conversation with a deliberately long episode title for a narrow screen"}],
      references:i===0&&!state.removed?[{id:"f".repeat(32),title:"Earlier synthetic conversation",seconds:8,
        usable:state.ready,reason:"source_changed"}]:[]}))});
  const job=()=>({id:jobId,revision:3,voice_matching:{comparison:{
    eligible_groups:state.compared?0:3,references_ready:state.ready,group_limit:32,task_id:null,
    status:state.compared?"complete":state.ready?"eligible":"setup_required"}}});
  await page.route("**/*",async route=>{
    const request=route.request(),url=new URL(request.url()),method=request.method();
    if(url.origin==="http://studio.invalid"&&(url.pathname==="/"||/^\/assets\/[\w.-]+$/.test(url.pathname)))
      return route.fulfill({path:fileURLToPath(new URL(`../../dist${url.pathname==="/"?"/index.html":url.pathname}`,import.meta.url))});
    const path=url.pathname.slice(4),json=data=>route.fulfill({json:data});
    const body=method==="GET"?undefined:request.postDataJSON();
    if(body)mutations.push({path,method,body});
    if(path==="/status")return json({model_ready:true,speaker_model_ready:true});
    if(path==="/library")return json({shows:[{feed,title:"Synthetic show"}],episodes:[
      {feed,identity:"episode-a",job_id:jobId,title:"Older unresolved interview",status:"held",duration_us:600e6,enclosures:[]}],counts:{}});
    if(path==="/library/artwork/resolve")return json({has_artwork:false,artwork_notice:""});
    if(path==="/library/people")return json(profile());
    if(path==="/shows/hosts/setup"&&method==="GET")return json(setup());
    if(path==="/shows/hosts/setup"&&method==="POST"){
      if(state.failed)return route.fulfill({status:409,json:{detail:"Confirmed sample changed. Choose a current example."}});
      assert.equal(body.consent,true);assert.equal(body.revision,7);assert.equal(body.samples.length,2);
      assert.equal(body.persist_consent,true);
      for(const sample of body.samples)assert.deepEqual(Object.keys(sample).sort(),["job_id","person_id","revision","speaker_id"]);
      state.ready=true;return json({task_ids:[],status:"complete"});
    }
    if(path===`/shows/hosts/references/${"f".repeat(32)}`&&method==="DELETE"){
      assert.deepEqual(body,{feed,revision:7});state.removed=true;return json(setup());
    }
    if(path===`/jobs/${jobId}`)return json(job());
    if(path===`/jobs/${jobId}/hosts/compare`){
      assert.deepEqual(body,{revision:3});state.compared=true;return json({task_id:null,status:"complete"});
    }
    if(path.includes("/portrait"))return route.fulfill({status:204});
    errors.push(`${method} ${url.pathname}`);return route.fulfill({status:404,json:{detail:"Unexpected synthetic request"}});
  });
  async function open(){await page.goto("http://studio.invalid");await page.getByRole("button",{name:"People",exact:true}).click();
    await expect(page.getByRole("heading",{name:"One-time local recurring-host setup",exact:true})).toBeVisible();}
  await open();
  return {page,state,mutations,errors,open};
}

test("one show-level setup survives reload; existing comparisons and reference removal stay explicit",async t=>{
  const {page,mutations,errors,open}=await fixture(t);
  const permission=page.getByRole("checkbox",{name:"Enable local voice comparisons for this podcast",exact:true});
  await expect(permission).toBeChecked();
  await expect(page.getByLabel("Confirmed example for Host One",{exact:true})).toBeVisible();
  await expect(page.getByLabel("Confirmed example for Host Two",{exact:true})).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
  await permission.focus();await page.keyboard.press("Tab");
  await expect(page.getByRole("checkbox",{name:/I permit strong confirmed host voice evidence/})).toBeFocused();
  assert.equal(mutations.filter(call=>call.path==="/shows/hosts/setup").length,0);
  await page.getByRole("button",{name:"Save host voice examples for this podcast",exact:true}).click();
  await expect(page.getByText("Host voice setup complete.",{exact:false})).toBeVisible();
  for(let i=0;i<2;i++){
    await open();await expect(permission).toBeChecked();
    await expect(page.getByRole("checkbox",{name:"Automatically save clean, human-confirmed host examples for this podcast",exact:true})).toBeChecked();
    await expect(page.getByRole("button",{name:"Save host voice examples for this podcast",exact:true})).toHaveCount(0);
  }
  assert.equal(mutations.filter(call=>call.path==="/shows/hosts/setup").length,1);
  await page.getByText("Check hosts in an older prepared episode",{exact:true}).click();
  await page.getByLabel("Prepared episode",{exact:true}).selectOption(jobId);
  const compare=page.getByRole("button",{name:"Compare saved hosts for this episode",exact:true});
  await expect(compare).toBeEnabled();await compare.click();
  await expect(page.getByText("Current host comparisons are complete.",{exact:false})).toBeVisible();
  assert.equal(mutations.filter(call=>call.path.endsWith("/hosts/compare")).length,1);
  await page.getByText("Saved voice examples",{exact:true}).click();
  await page.getByRole("button",{name:"Remove voice example from Earlier synthetic conversation",exact:true}).click();
  await open();
  assert.equal(mutations.filter(call=>call.path==="/shows/hosts/setup").length,1);
  assert.equal(mutations.filter(call=>call.method==="DELETE").length,1);
  assert.deepEqual(errors,[]);
});

test("missing clean evidence and stale setup are explicit, without per-episode enable ceremonies",async t=>{
  const missing=await fixture(t,{missing:true});
  await expect(missing.page.getByText("One clean, confirmed voice example is needed.",{exact:true})).toHaveCount(2);
  await expect(missing.page.getByRole("button",{name:"Save host voice examples for this podcast",exact:true})).toHaveCount(0);
  assert.equal(missing.mutations.filter(call=>call.path==="/shows/hosts/setup").length,0);
  const stale=await fixture(t);stale.state.failed=true;
  await stale.page.getByRole("button",{name:"Save host voice examples for this podcast",exact:true}).click();
  await expect(stale.page.getByRole("alert")).toContainText("Confirmed sample changed");
  await expect(stale.page.getByText("Host voice setup complete.",{exact:false})).toHaveCount(0);
  assert.deepEqual([...missing.errors,...stale.errors],[]);
});
