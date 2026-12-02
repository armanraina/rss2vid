import assert from "node:assert/strict";
import {spawn,spawnSync} from "node:child_process";
import {randomUUID} from "node:crypto";
import {once} from "node:events";
import {mkdir,readFile,rm} from "node:fs/promises";
import {resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {test} from "node:test";
import {chromium,expect} from "@playwright/test";

test("full and camera reviews each have one explicit private action and preserve local-only approval",
  {timeout:60000},async t=>{
  const project=resolve(".."),folder=resolve(project,".pytest_cache\\host-followup-e2e");
  await mkdir(folder,{recursive:true});
  const nonce=randomUUID(),root=resolve(folder,`private-${nonce}`),origin="http://127.0.0.1:8779";
  const movie=resolve(folder,`private-${nonce}.mp4`);
  const encoded=spawnSync("ffmpeg",["-v","error","-f","lavfi","-i","color=c=navy:s=320x180:r=10",
    "-t","2","-c:v","libx264","-threads","2","-pix_fmt","yuv420p","-movflags","+faststart",movie],
    {encoding:"utf8",timeout:30000});
  assert.equal(encoded.status,0,encoded.stderr);
  const bytes=await readFile(movie);
  const service=spawn(resolve(project,".venv\\Scripts\\python.exe"),["tests\\host_followup_fixture.py",root,nonce],
    {cwd:project,stdio:["ignore","pipe","pipe"]});
  let log="",browser,metadata;
  service.stdout.on("data",data=>log+=data);service.stderr.on("data",data=>log+=data);
  t.after(async()=>{
    await browser?.close();
    if(metadata)try{await fetch(`${origin}/api/fixture/stop`,{method:"POST",
      headers:{Origin:origin,"Content-Type":"application/json",Connection:"close"},
      body:JSON.stringify({nonce}),signal:AbortSignal.timeout(2000)});}catch{}
    if(service.exitCode===null)await Promise.race([once(service,"exit"),delay(5000)]);
    if(service.exitCode===null){service.kill();await once(service,"exit");}
    service.stdout.destroy();service.stderr.destroy();
    await rm(root,{recursive:true,force:true,maxRetries:20,retryDelay:100});
    await rm(movie,{force:true});
  });
  for(let i=0;i<75;i++){
    if(service.exitCode!==null)throw new Error(log);
    try {const response=await fetch(`${origin}/api/fixture`,{headers:{Connection:"close"}});
      const value=await response.json();if(value.nonce===nonce){metadata=value;break;}}catch{}
    await delay(200);
  }
  assert.ok(metadata,log);
  browser=await chromium.launch();
  const page=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[],submitted=[],decisions=[];
  page.on("pageerror",error=>errors.push(error.message));
  const job=await(await page.request.get(`${origin}/api/jobs/${metadata.id}?editor=true`)).json();
  job.tasks=[];job.library_item=null;
  job.speaker_readiness={...job.speaker_readiness,ready:true,unresolved:[],unclustered_passages:[]};
  job.artifacts=["episode","camera"].map((output,index)=>({
    id:(index?"d":"e").repeat(32),key:(index?"c":"f").repeat(64),decision:"needs review",
    note:"",stale:false,sample:false,snapshot:{output_id:output,title:metadata.title,start_us:0,end_us:20e6}}));
  const destination={channel_id:"a",channel_title:"Test channel"};
  await page.route(/\/api\/library(?:\?.*)?$/,route=>route.fulfill({json:{
    shows:[{feed:metadata.feed,title:"Test show"}],episodes:[{feed:metadata.feed,identity:"episode",
      title:metadata.title,job_id:metadata.id,status:"review",duration_us:20e6,enclosures:[]}],counts:{}}}));
  await page.route("**/api/status",route=>route.fulfill({json:{model_ready:true,speaker_model_ready:true}}));
  await page.route("**/api/library/artwork/resolve",route=>route.fulfill({json:{has_artwork:false}}));
  await page.route("**/api/library/settings?*",route=>route.fulfill({json:{revision:0,values:{},destination}}));
  await page.route(new RegExp(`/api/jobs/${metadata.id}\\?editor=true$`),route=>route.fulfill({json:job}));
  await page.route("**/api/youtube/status",route=>route.fulfill({json:{
    configured:true,channel:{id:"a",title:"Test channel"},message:""}}));
  await page.route(/\/api\/youtube\/artifacts\/[a-f0-9]+$/,route=>route.fulfill({json:{transfer:null}}));
  await page.route("**/api/artifacts/*/video.mp4",route=>route.fulfill({contentType:"video/mp4",body:bytes}));
  await page.route("**/api/artifacts/*/preview.png",route=>route.fulfill({contentType:"image/png",
    body:Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==","base64")}));
  await page.route("**/api/library/jobs/*/camera",route=>route.fulfill({json:{state:"ready",source_ready:true,
    recording:{id:"b".repeat(32),name:"Test camera.mp4",duration_us:20e6,video_start_us:0,video_end_us:20e6},
    alignment:{start_us:0,end_us:20e6,offset_us:0,rate_ppm:0,spans:[{start_us:0,end_us:20e6}]}}}));
  await page.route("**/api/youtube/artifacts/*/approve-private",route=>{
    const body=route.request().postDataJSON();submitted.push(body);
    const artifact=job.artifacts.find(item=>item.key===body.expected_key);
    assert.ok(artifact);assert.equal(body.watched,true);assert.equal(body.visibility,"private");
    artifact.decision="approved";
    job.tasks=[{id:"8".repeat(32),kind:"youtube-upload",status:"queued",progress:0,message:"Waiting"}];
    return route.fulfill({json:{id:"9".repeat(32),status:"ready",task_id:"8".repeat(32)}});
  });
  await page.route("**/api/artifacts/*/decision",route=>{
    const body=route.request().postDataJSON();decisions.push(body);
    const id=route.request().url().split("/").at(-2);
    job.artifacts.find(item=>item.id===id).decision=body.decision;
    return route.fulfill({json:{}});
  });
  await page.goto(`${origin}/#episode=${metadata.id}&output=episode`);
  await expect(page.getByRole("button",{name:"Review full video",exact:true})).toHaveCount(1);
  await expect(page.getByRole("button",{name:"Watch full video",exact:true})).toHaveCount(0);
  await page.getByRole("button",{name:"Review full video",exact:true}).click();
  const submit=page.getByRole("button",{name:"Approve and upload privately",exact:true});
  await expect(submit).toBeVisible();
  await expect(page.getByLabel("Visibility",{exact:true})).toHaveCount(0);
  const watched=page.getByRole("checkbox",{
    name:"I watched this exact full video and checked captions, speakers and audio.",exact:true});
  await watched.check();
  await expect(submit).toBeDisabled();
  await watched.uncheck();
  await page.getByLabel(/^Is this video made for kids\?/).selectOption("no");
  await expect(submit).toBeDisabled();
  assert.equal(submitted.length,0);assert.equal(decisions.length,0);
  await watched.check();
  await page.getByLabel("Current full episode video",{exact:true}).dispatchEvent("error");
  await expect(watched).not.toBeChecked();
  await expect(submit).toBeDisabled();
  await page.getByLabel("Current full episode video",{exact:true}).dispatchEvent("loadeddata");
  await watched.check();
  await expect(submit).toBeEnabled();
  await submit.click();
  await expect.poll(()=>submitted.length).toBe(1);
  assert.equal(submitted[0].expected_key,"f".repeat(64));
  assert.equal(decisions.length,0);
  job.tasks=[];
  await page.reload();
  await page.getByRole("button",{name:/^Camera edition/}).click();
  await expect(submit).toBeVisible();
  await page.getByLabel(/^Is this video made for kids\?/).selectOption("no");
  await expect(submit).toBeDisabled();
  const cameraWatched=page.getByRole("checkbox",{name:/^I watched this exact full camera edition/});
  await cameraWatched.check();
  await expect(submit).toBeEnabled();
  await submit.click();
  await expect.poll(()=>submitted.length).toBe(2);
  assert.equal(submitted[1].expected_key,"c".repeat(64));
  assert.equal(decisions.length,0);
  job.tasks=[];job.artifacts[1].decision="needs review";
  await page.reload();
  await cameraWatched.check();
  await page.getByText("Save locally instead",{exact:true}).click();
  await page.getByRole("button",{name:"Approve for local export",exact:true}).click();
  await expect.poll(()=>decisions.length).toBe(1);
  assert.equal(submitted.length,2);
  await expect(page.getByRole("button",{name:"Export full camera edition locally",exact:true})).toBeVisible();
  job.tasks=[{id:"7".repeat(32),kind:"transcript-refresh",status:"running",progress:.4,message:"Refreshing transcript"}];
  await page.reload();
  await expect(page.getByRole("button",{name:"Auto-sync camera",exact:true})).toBeEnabled();
  await expect(page.getByRole("button",{name:"Remove camera recording",exact:true})).toBeDisabled();
  await expect(page.getByRole("button",{name:"Render full camera edition",exact:true})).toBeDisabled();
  assert.deepEqual(errors,[]);
});
