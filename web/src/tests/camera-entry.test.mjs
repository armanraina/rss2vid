import assert from "node:assert/strict";
import {test} from "node:test";
import {fileURLToPath} from "node:url";
import {chromium,expect} from "@playwright/test";

async function fixture(t,{empty=false}={}){
  const browser=await chromium.launch();
  t.after(()=>browser.close());
  const page=await browser.newPage(),mutations=[],errors=[];
  page.on("pageerror",error=>errors.push(error.message));
  const feed="https://podcast.invalid/camera";
  const row={feed,identity:"episode-one",title:"Synthetic episode",episode_header:"Episode 1",
    duration_us:60e6,status:"new",enclosures:[],job_id:null};
  const state={releaseRefresh:null,failed:false,cancelled:false};
  await page.route("**/*",async route=>{
    const url=new URL(route.request().url()),path=url.pathname.slice(4),method=route.request().method();
    if(url.origin==="http://studio.invalid"&&(url.pathname==="/"||/^\/assets\/[\w.-]+$/.test(url.pathname)))
      return route.fulfill({path:fileURLToPath(new URL(`../../dist${url.pathname==="/"?"/index.html":url.pathname}`,import.meta.url))});
    const json=data=>route.fulfill({json:data});
    if(method==="POST")mutations.push(path);
    if(path==="/status")return json({model_ready:true,speaker_model_ready:true});
    if(path==="/library")return json({shows:[{feed,title:"Synthetic show"}],episodes:empty?[]:[row],counts:{}});
    if(path==="/library/people")return json({feed,people:[]});
    if(path==="/library/artwork/resolve")return json({has_artwork:false,artwork_notice:""});
    if(path==="/library/feeds"){
      await new Promise(resolve=>{state.releaseRefresh=resolve;});
      return json({artwork:{has_artwork:false,artwork_notice:""}});
    }
    if(path==="/library/camera/pick"){
      if(state.failed)return route.fulfill({status:409,json:{detail:"The desktop recording picker is already open."}});
      return json(state.cancelled?null:{id:"a".repeat(32),name:"Synthetic.mov",duration_us:60e6,
        capture_time:null,suggestions:empty?[]:[{identity:row.identity,title:row.title,reason:"Synthetic fixture"}]});
    }
    errors.push(`Unexpected ${method} ${url.pathname}`);
    return route.fulfill({status:404,json:{detail:"Unexpected fixture request"}});
  });
  await page.goto("http://studio.invalid");
  const button=name=>page.getByRole("button",{name,exact:true});
  await expect(button("Add camera recording")).toBeVisible();
  return {page,button,state,mutations,errors};
}

test("native selection stays usable during an unrelated refresh; attaching still waits",async t=>{
  const {page,button,state,mutations,errors}=await fixture(t);
  await button("Refresh RSS").click();
  await expect(button("Refresh RSS")).toBeDisabled();
  await expect(button("Add camera recording")).toBeEnabled();
  await button("Add camera recording").click();
  const panel=page.getByRole("region",{name:"Match camera recording",exact:true});
  await expect(panel).toBeVisible();
  await expect(button("Attach to selected episode")).toBeDisabled();
  await expect(button("Refresh RSS")).toBeDisabled();
  assert.equal(mutations.filter(path=>path==="/library/camera/pick").length,1);
  assert.equal(mutations.filter(path=>path==="/library/camera/attach").length,0);
  state.releaseRefresh();
  await expect(button("Attach to selected episode")).toBeEnabled();
  await button("Cancel").click();
  await expect(panel).toHaveCount(0);
  assert.equal(mutations.filter(path=>path==="/library/camera/attach").length,0);
  assert.deepEqual(errors,[]);
});

test("an unloaded catalog does not block the picker; errors and cancel do not attach",async t=>{
  const {page,button,state,mutations,errors}=await fixture(t,{empty:true});
  await expect(button("Add camera recording")).toBeEnabled();
  state.failed=true;
  await button("Add camera recording").click();
  await expect(page.getByRole("alert")).toContainText("desktop recording picker is already open");
  await expect(button("Add camera recording")).toBeEnabled();
  state.failed=false;state.cancelled=true;
  await button("Add camera recording").click();
  await expect(button("Add camera recording")).toBeEnabled();
  state.cancelled=false;
  await button("Add camera recording").click();
  await expect(page.getByRole("region",{name:"Match camera recording",exact:true})).toBeVisible();
  await expect(button("Attach to selected episode")).toBeDisabled();
  await expect(page.getByText(/episode list is not available yet/i)).toBeVisible();
  assert.equal(mutations.filter(path=>path==="/library/camera/attach").length,0);
  assert.deepEqual(errors,[]);
});
