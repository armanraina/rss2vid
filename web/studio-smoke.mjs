import {chromium,expect} from "@playwright/test";
import {readFileSync,writeFileSync} from "node:fs";
import {join} from "node:path";
import {spawnSync} from "node:child_process";
import {createHash} from "node:crypto";

const root=process.env.STUDIO_DATA;
if(!root)throw new Error("STUDIO_DATA must identify the isolated synthetic fixture.");
const evidence=JSON.parse(readFileSync(join(root,"studio-verification.json"),"utf8"));
if(!evidence.synthetic_fixture)throw new Error("Never run this on user data.");
const base=process.env.REVIEW_URL || "http://127.0.0.1:8766";
const browser=await chromium.launch();
const page=await browser.newPage({viewport:{width:1440,height:1050}});
const errors=[];
page.on("pageerror",error=>errors.push(error.message));
const url=`${base}/api/jobs/${evidence.job_id}`;
const get=async()=>(await page.request.get(url)).json();
const saved=async()=>{
  try {await expect(page.getByRole("status",{name:"Save status"})).toHaveText("Saved automatically");}
  catch(error){throw new Error(`${error.message}\n${await page.getByRole("alert").allTextContents()}`);}
};
const studio=async()=>page.getByRole("tab",{name:"studio",exact:true}).click();
const name=n=>page.getByLabel(`Name for Speaker ${n}`,{exact:true});
const main=n=>page.getByLabel(`Main speaker in video: Speaker ${n}`,{exact:true});
const minor=n=>page.getByLabel(`Not a main speaker: Speaker ${n}`,{exact:true});
const title=()=>page.getByLabel("Episode title",{exact:true});
async function waitTask(previous) {
  let task;
  await expect.poll(async()=>{
    task=(await get()).tasks.find(t=>!previous.includes(t.id)&&t.kind==="render");
    if(task?.status==="failed")throw new Error(task.message);
    return task?.status;
  },{timeout:180000}).toBe("succeeded");
  return (await get()).artifacts.find(a=>a.id===task.artifact_id) ||
    (await get()).artifacts.find(a=>!a.stale&&a.snapshot.start_us===task.input?.snapshot?.start_us);
}
async function sample(start) {
  await studio();
  await page.getByLabel("Sample start",{exact:true}).fill(String(start));
  await page.getByLabel("Sample length",{exact:true}).fill("3");
  const before=(await get()).tasks.map(t=>t.id);
  await page.getByRole("button",{name:"Render landscape sample",exact:true}).click();
  await waitTask(before);
  const artifact=(await get()).artifacts.find(a=>!a.stale&&a.sample&&a.snapshot.start_us===start*1e6);
  expect(artifact).toBeTruthy();
  expect(artifact.snapshot.end_us).toBe((start+3)*1e6);
  return artifact;
}
function verifyAudio(artifact,job) {
  const directory=join(root,"jobs",job.id);
  const decode=args=>{
    const result=spawnSync("ffmpeg",["-v","error",...args,"-map","0:a:0","-t","3",
      "-ar","48000","-ac","1","-f","f32le","pipe:1"],{maxBuffer:5*1024*1024});
    expect(result.status,result.stderr?.toString()).toBe(0);
    return result.stdout;
  };
  const actual=decode(["-i",join(directory,artifact.directory,"video.mp4")]);
  const expected=decode(["-ss",String(artifact.snapshot.start_us/1e6),"-i",join(directory,job.source)]);
  const count=Math.min(actual.length,expected.length)/4;
  let dot=0,left=0,right=0;
  for(let i=0;i<count;i++){
    const a=actual.readFloatLE(i*4),b=expected.readFloatLE(i*4);
    dot+=a*b;left+=a*a;right+=b*b;
  }
  const correlation=dot/Math.sqrt(left*right);
  expect(correlation).toBeGreaterThan(.95);
  return {hash:createHash("sha256").update(actual).digest("hex"),correlation};
}
try {
  await page.goto(base);
  await page.locator("nav.projects button").filter({hasText:evidence.title}).click();
  await expect(page.getByRole("tab")).toHaveCount(3);
  await expect(page.locator(".main-speakers .speaker-card")).toHaveCount(3);
  expect(await page.locator(".transcript-editor select").count()).toBe(0);
  expect(await page.getByLabel(/Featured speaker/).count()).toBe(0);
  await expect.poll(()=>page.locator(".source-player audio").evaluate(a=>a.currentTime)).toBe(20);
  expect((await get()).speaker_summaries.find(s=>s.id===evidence.ids[0]).total_us).toBe(62e6);
  await name(3).fill("Casey");
  await saved();
  expect((await get()).speakers[2]).toMatchObject({name:"Casey",confirmed:true,portrait_confirmed:false});
  await main(3).click();await saved();
  expect((await get()).visual.featured).toHaveLength(3);
  await minor(3).click();await saved();
  await expect(page.locator(".main-speakers .speaker-card")).toHaveCount(2);
  await page.getByText(/Other voices and recovery \(/,{exact:false}).click();
  await minor(3).click();await saved();
  await expect(page.locator(".main-speakers .speaker-card")).toHaveCount(3);
  expect((await get()).visual.featured).not.toContain(evidence.ids[2]);
  await main(3).click();await saved();
  await minor(5).click();await saved();
  await expect(page.locator(".main-speakers .speaker-card")).toHaveCount(4);
  expect((await get()).speaker_summaries.find(s=>s.id===evidence.ids[3]).total_us).toBe(60e6);
  await minor(5).click();await saved();
  await expect(page.locator(".main-speakers .speaker-card")).toHaveCount(3);
  expect((await get()).speakers).toHaveLength(5);

  let release,received;
  const gate=new Promise(resolve=>release=resolve),captured=new Promise(resolve=>received=resolve);
  let patches=0;
  await page.route(url,async route=>{
    if(route.request().method()==="PATCH" && ++patches===1){received();await gate;}
    await route.continue();
  });
  await name(1).fill("Ari revised");
  await captured;
  await title().fill("Studio latest edits");
  release();await saved();
  await page.unroute(url);
  expect((await get()).title).toBe("Studio latest edits");
  expect((await get()).speakers[0].name).toBe("Ari revised");
  expect(patches).toBeGreaterThanOrEqual(2);

  await title().fill("Unsaved local draft");
  const revision=(await get()).revision;
  const external=await page.request.patch(url,{headers:{Origin:base},data:{revision,title:"External edit"}});
  expect(external.ok()).toBe(true);
  await expect(page.getByRole("alert")).toContainText("Edits not saved");
  expect((await get()).title).toBe("External edit");
  const tasksBefore=(await get()).tasks.length;
  await page.getByRole("button",{name:"Render landscape sample",exact:true}).click();
  await expect(page.getByRole("alert")).toContainText("Another edit changed");
  expect((await get()).tasks).toHaveLength(tasksBefore);
  page.once("dialog",dialog=>dialog.accept());
  await page.getByRole("button",{name:"Reload saved version",exact:true}).click();
  await expect(title()).toHaveValue("External edit");
  await page.route(url,route=>route.request().method()==="PATCH"?route.abort():route.continue());
  await title().fill("Recovered browser draft");
  await expect(page.getByRole("alert")).toContainText("Edits not saved");
  await page.unroute(url);
  page.once("dialog",dialog=>dialog.accept());
  await page.reload();
  await page.locator("nav.projects button").filter({hasText:"External edit"}).click();
  await saved();
  expect((await get()).title).toBe("Recovered browser draft");
  await title().fill("Pending edits included in preview");
  await page.getByRole("button",{name:"Preview layouts at sample start",exact:true}).click();
  await expect.poll(()=>page.getByAltText("Vertical visual preset preview").evaluate(i=>i.naturalHeight)).toBe(960);
  expect((await get()).title).toBe("Pending edits included in preview");

  await page.getByRole("button",{name:"Choose Margin Notes",exact:true}).click();await saved();
  expect((await get()).visual.featured).toHaveLength(3);
  await page.getByRole("button",{name:"Choose Studio Ring",exact:true}).click();await saved();
  await page.getByLabel("Sample start",{exact:true}).fill("145");
  await page.getByRole("button",{name:"Preview layouts at sample start",exact:true}).click();
  await expect.poll(()=>page.getByAltText("Vertical visual preset preview").evaluate(i=>i.naturalHeight)).toBe(960);
  await page.getByRole("tab",{name:"clips",exact:true}).click();
  const taskIds=(await get()).tasks.map(t=>t.id);
  await page.getByRole("button",{name:"Render vertical",exact:true}).click();
  await waitTask(taskIds);
  const final=(await get()).artifacts.find(a=>!a.sample&&!a.stale);
  expect(final).toBeTruthy();
  const card=page.locator(".artifact").filter({hasText:final.snapshot.title});
  await card.getByRole("button",{name:"Approve this file",exact:true}).click();
  await expect(card.locator(".badge")).toHaveText("approved");
  const first=await sample(20),second=await sample(90);
  expect(first.hashes["video.mp4"]).not.toBe(second.hashes["video.mp4"]);
  const firstAudio=verifyAudio(first,await get()),secondAudio=verifyAudio(second,await get());
  expect(firstAudio.hash).not.toBe(secondAudio.hash);
  const retained=(await get()).artifacts.find(a=>a.id===final.id);
  expect(retained).toMatchObject({key:final.key,stale:false,decision:"approved"});
  await page.getByRole("button",{name:"Export approved files locally",exact:true}).click();
  await expect(page.getByText(/Approved files copied locally/)).toBeVisible();
  const hostile=await page.request.patch(url,{headers:{Origin:"https://evil.example"},
    data:{revision:(await get()).revision,title:"Not permitted"}});
  expect(hostile.status()).toBe(403);
  await studio();
  await page.getByRole("button",{name:"Preview layouts at sample start",exact:true}).click();
  await expect.poll(()=>page.getByAltText("Vertical visual preset preview").evaluate(i=>i.naturalHeight)).toBe(960);
  await page.screenshot({path:join(root,"studio-ui.png"),fullPage:false});
  expect(errors).toEqual([]);
  Object.assign(evidence,{browser_verified:true,normal_caption_speaker_fields:0,main_speakers:3,
    autosave_in_flight_retained:true,conflict_did_not_overwrite:true,browser_draft_recovered:true,
    speech_first_us:20e6,custom_samples:[first.id,second.id],
    source_audio_correlations:[firstAudio.correlation,secondAudio.correlation],final_approval_retained:final.id});
  writeFileSync(join(root,"studio-verification.json"),JSON.stringify(evidence,null,2));
  console.log("Studio browser acceptance passed",JSON.stringify(evidence));
} finally {await browser.close();}
