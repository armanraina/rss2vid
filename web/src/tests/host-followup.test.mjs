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
  const page=await browser.newPage(),mutations=[],errors=[];
  page.on("pageerror",error=>errors.push(error.message));
  page.on("request",request=>{if(request.method()==="POST")mutations.push(new URL(request.url()).pathname);});
  await page.route(/\/api\/library(?:\?.*)?$/,route=>route.fulfill({json:{
    shows:[{feed:metadata.feed,title:"Synthetic show"}],episodes:[{feed:metadata.feed,identity:"synthetic",
      title:metadata.title,job_id:metadata.id,status:"held",duration_us:240e6,enclosures:[]}],counts:{}}}));
  await page.route("**/api/status",route=>route.fulfill({json:{model_ready:true,speaker_model_ready:true}}));
  await page.route("**/api/library/artwork/resolve",route=>route.fulfill({json:{has_artwork:false}}));
  await page.goto(origin);
  await page.getByRole("button",{name:`Details and actions for ${metadata.title}`,exact:true}).click();
  await page.getByRole("button",{name:"Audio source…",exact:true}).click();
  await expect(page.getByText("Preparing known host voices for this podcast. No sample selection is needed.",{exact:true})).toBeVisible();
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
  assert.deepEqual(errors,[]);
  await writeFile(resolve(folder,"result.json"),JSON.stringify({capture_followup:capture.tasks[0].kind,
    hosts_matched:metadata.hosts.map(host=>host.name),reload_persisted:true,unknown_abstained:true,
    manual_matching_posts:0,idle_duplicate_tasks:0,synthetic:true},null,2));
});
