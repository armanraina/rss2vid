import {chromium,expect} from "@playwright/test";
import {readFileSync,writeFileSync,existsSync} from "node:fs";
import {join} from "node:path";
import {createHash} from "node:crypto";
import {spawnSync} from "node:child_process";

const root=process.env.VISUAL_DATA;
if (!root || !process.env.VISUAL_SCREENSHOT) throw new Error("Provide isolated fixture data and screenshot paths");
const path=join(root,"visual-verification.json");
const evidence=JSON.parse(readFileSync(path,"utf8"));
if (!evidence.synthetic_fixture) throw new Error("Only use self-created fixture data");
const base=process.env.REVIEW_URL || "http://127.0.0.1:8766";
const browser=await chromium.launch();
const page=await browser.newPage({viewport:{width:1440,height:1000}});
const errors=[];
page.on("pageerror",error=>errors.push(error.message));
const getJob=async()=>(await page.request.get(`${base}/api/jobs/${evidence.job_id}`)).json();
const timings=job=>job.cues.map(c=>[c.start_us,c.end_us,c.text]);
async function open(tab) {
  await page.goto(base);
  await page.locator("nav.projects button").filter({hasText:evidence.title}).click();
  await page.getByRole("tab",{name:tab,exact:true}).click();
}
async function save() {
  await page.getByRole("button",{name:"Save edits",exact:true}).click();
  await expect(page.getByRole("button",{name:"Saved",exact:true})).toBeVisible();
}
async function preview(at=2) {
  await page.locator("audio").evaluate((audio,seconds)=>{
    audio.currentTime=seconds;audio.dispatchEvent(new Event("timeupdate"));
  },at);
  await page.getByRole("button",{name:"Preview look at playhead",exact:true}).click();
  await expect.poll(()=>page.getByAltText("Landscape visual preset preview").evaluate(img=>img.naturalWidth)).toBe(960);
  await expect.poll(()=>page.getByAltText("Vertical visual preset preview").evaluate(img=>img.naturalHeight)).toBe(960);
}
async function setInput(label,value) {
  await page.getByLabel(label,{exact:true}).evaluate((input,next)=>{
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value").set.call(input,next);
    input.dispatchEvent(new Event("input",{bubbles:true}));
    input.dispatchEvent(new Event("change",{bubbles:true}));
  },value);
}
async function portraitDetails(label) {
  const card=page.locator(".speaker-card").filter({has:page.getByLabel(`Name for ${label}`,{exact:true})});
  if (!await card.locator("details").evaluate(el=>el.open)) await card.locator("summary").click();
}
async function renderSample() {
  const taskIds=(await getJob()).tasks.map(t=>t.id);
  await page.getByRole("tab",{name:"review",exact:true}).click();
  await page.getByRole("button",{name:"Landscape sample",exact:true}).click();
  await expect.poll(async()=>{
    const task=(await getJob()).tasks.find(t=>!taskIds.includes(t.id)&&t.kind==="render");
    if (task?.status==="failed") throw new Error(task.message);
    return task?.status;
  },{timeout:90000}).toBe("succeeded");
  const artifact=(await getJob()).artifacts.find(a=>!a.stale&&a.sample);
  expect(artifact).toBeTruthy();
  const video=await page.request.get(`${base}/api/artifacts/${artifact.id}/video.mp4`);
  const probe=spawnSync("ffprobe",["-v","error","-show_streams","-of","json","-i","pipe:0"],{input:await video.body()});
  expect(probe.status).toBe(0);
  const stream=JSON.parse(probe.stdout).streams.find(s=>s.codec_type==="video");
  expect([stream.width,stream.height]).toEqual([960,540]);
  await expect(page.locator(".artifact").filter({hasText:"Non-final sample"}).getByRole("button",{name:"Approve this file"})).toBeDisabled();
  return artifact;
}
try {
  const initial=await getJob();
  const reset=await page.request.patch(`${base}/api/jobs/${evidence.job_id}`,{headers:{Origin:base},
    data:{revision:initial.revision,visual:{preset:"margin_notes",background:"#f4edd8",accent:"#b14022",
      caption_size:"standard",effect:"soft_rim",waveform:true,featured:initial.visual.featured}}});
  expect(reset.ok()).toBe(true);
  await open("review");
  const before=await getJob();
  const current=before.artifacts.filter(a=>!a.stale&&!a.sample);
  expect(current).toHaveLength(2);
  for (const card of await page.locator(".artifact").all()) {
    await card.getByRole("button",{name:"Approve this file",exact:true}).click();
    await expect(card.locator(".badge")).toHaveText("approved");
  }
  await page.getByRole("button",{name:"Export approved files locally",exact:true}).click();
  await expect(page.getByText(/Approved files copied locally/)).toBeVisible();
  const response=await page.request.post(`${base}/api/jobs/${evidence.job_id}/export`,{headers:{Origin:base}});
  expect(response.ok()).toBe(true);
  const exported=(await response.json()).directory;
  expect(existsSync(join(exported,"review.json"))).toBe(true);
  for (const artifact of JSON.parse(readFileSync(join(exported,"review.json"),"utf8")).artifacts) {
    const video=readFileSync(join(exported,artifact.snapshot.output_id,artifact.key,"video.mp4"));
    expect(createHash("sha256").update(video).digest("hex")).toBe(artifact.hashes["video.mp4"]);
  }
  await page.locator("video").first().evaluate(el=>el.play());
  await expect.poll(()=>page.locator("video").first().evaluate(el=>el.currentTime)).toBeGreaterThan(.1);
  await page.locator("video").first().evaluate(el=>el.pause());
  await page.getByRole("tab",{name:"brand",exact:true}).click();
  await page.getByRole("button",{name:"Choose Studio Ring",exact:true}).click();
  await page.getByLabel("Visual caption size",{exact:true}).selectOption("large");
  await page.getByLabel("Visual rim effect",{exact:true}).selectOption("outline");
  await page.getByLabel("Show mixed-track waveform",{exact:true}).uncheck();
  await save();
  let job=await getJob();
  expect(job.visual).toMatchObject({preset:"studio_ring",caption_size:"large",effect:"outline",waveform:false});
  expect(job.artifacts.filter(a=>current.some(c=>c.id===a.id)).every(a=>a.stale)).toBe(true);
  await preview();
  const offSample=await renderSample();
  expect(offSample.snapshot.scene.settings).toMatchObject({caption_size:"large",effect:"outline",waveform:false});
  await open("brand");
  await expect(page.getByRole("button",{name:"Choose Studio Ring",exact:true})).toHaveAttribute("aria-pressed","true");
  await page.getByRole("button",{name:"Choose Margin Notes",exact:true}).click();
  await page.getByLabel("Visual caption size",{exact:true}).selectOption("standard");
  await page.getByLabel("Visual rim effect",{exact:true}).selectOption("soft_rim");
  await page.getByLabel("Show mixed-track waveform",{exact:true}).check();
  await save();
  await preview();
  expect((await getJob()).artifacts.filter(a=>current.some(c=>c.id===a.id)).every(a=>!a.stale)).toBe(true);

  await page.getByRole("tab",{name:"speakers",exact:true}).click();
  const [featured,,guest]=before.speakers;
  await portraitDetails(guest.label);
  await setInput(`Portrait zoom for ${guest.label}`,"1.25");
  await save();
  expect((await getJob()).artifacts.filter(a=>current.some(c=>c.id===a.id)).every(a=>!a.stale)).toBe(true);
  await portraitDetails(featured.label);
  const upload=page.getByLabel(`Attach portrait for ${featured.label}`,{exact:true});
  await expect(upload).toBeDisabled();
  await page.getByLabel(`Portrait rights for ${featured.label}`,{exact:true}).check();
  await upload.setInputFiles(join(root,"jobs",evidence.job_id,"assets",featured.portrait));
  await expect(page.getByText("Local portrait attached. Only visible changes make previous versions stale.",{exact:true})).toBeVisible();
  await expect(page.getByLabel(`Portrait rights for ${featured.label}`,{exact:true})).not.toBeChecked();
  await setInput(`Portrait x for ${featured.label}`,".2");
  await setInput(`Portrait zoom for ${featured.label}`,"1.5");
  await save();
  job=await getJob();
  expect(job.speakers[0].crop).toEqual({x:.2,y:.5,zoom:1.5});
  expect(job.artifacts.filter(a=>current.some(c=>c.id===a.id)).every(a=>a.stale)).toBe(true);
  await open("speakers");
  await portraitDetails(featured.label);
  await expect(page.getByLabel(`Portrait zoom for ${featured.label}`,{exact:true})).toHaveValue("1.5");
  await page.getByLabel(`Name for ${featured.label}`,{exact:true}).fill("Ari renamed");
  await page.getByLabel(`I listened and confirmed ${featured.label}'s name`,{exact:true}).check();
  await save();
  expect((await getJob()).speakers[0].portrait_confirmed).toBe(false);
  await expect(page.getByText("Output uses initials until you reconfirm portrait ownership.",{exact:true})).toBeVisible();
  const fallbackSample=await renderSample();
  expect(fallbackSample.snapshot.scene.slots[0].portrait).toBe("");
  await page.getByRole("tab",{name:"speakers",exact:true}).click();
  await portraitDetails(featured.label);
  await page.getByLabel(`Confirm portrait for ${featured.label}`,{exact:true}).check();
  await save();
  expect((await getJob()).speakers[0].portrait_confirmed).toBe(true);
  await page.getByLabel(`Name for ${featured.label}`,{exact:true}).fill(featured.name);
  await page.getByLabel(`I listened and confirmed ${featured.label}'s name`,{exact:true}).check();
  await save();
  await page.getByLabel(`Confirm portrait for ${featured.label}`,{exact:true}).check();
  await setInput(`Portrait x for ${featured.label}`,".5");
  await setInput(`Portrait zoom for ${featured.label}`,"1");
  await save();
  await page.getByLabel("Show speaker turns",{exact:true}).selectOption("all");
  for (const index of [3,4]) {
    await page.getByLabel(`Confirm overlap attribution for turn ${index+1}`,{exact:true}).click();
    await expect.poll(async()=>(await getJob()).speaker_turns[index].confirmed).toBe(true);
    await expect(page.getByLabel(`Confirm overlap attribution for turn ${index+1}`,{exact:true})).toBeChecked();
  }
  for (const index of [3,4]) {
    await page.getByLabel(`Confirm overlap attribution for turn ${index+1}`,{exact:true}).click();
    await expect.poll(async()=>(await getJob()).speaker_turns[index].confirmed).toBe(false);
    await expect(page.getByLabel(`Confirm overlap attribution for turn ${index+1}`,{exact:true})).not.toBeChecked();
  }
  await page.getByRole("tab",{name:"brand",exact:true}).click();
  await setInput("Visual background","#ffffff");
  await setInput("Visual accent","#ffffff");
  await page.getByRole("button",{name:"Save edits",exact:true}).click();
  await expect(page.getByRole("alert")).toContainText(/contrast.*4.5/i);
  await page.getByRole("button",{name:"Choose Margin Notes",exact:true}).click();
  await save();
  await preview();
  await page.locator(".visual-controls").screenshot({path:process.env.VISUAL_SCREENSHOT});
  const after=await getJob();
  expect(timings(after)).toEqual(timings(before));
  const source=await page.request.get(`${base}/api/jobs/${evidence.job_id}/source`);
  expect(createHash("sha256").update(await source.body()).digest("hex")).toBe(evidence.source_hash);
  const hostile=await page.request.post(`${base}/api/jobs/${evidence.job_id}/visual-preview`,{
    headers:{Origin:"https://evil.invalid"},data:{revision:after.revision,visual:after.visual,at_us:0,format:"landscape"}});
  expect(hostile.status()).toBe(403);
  expect((await getJob()).revision).toBe(after.revision);
  expect(errors).toEqual([]);
  for (const artifact of (await getJob()).artifacts.filter(a=>!a.stale&&!a.sample)) {
    await page.request.post(`${base}/api/artifacts/${artifact.id}/decision`,{
      headers:{Origin:base},data:{decision:"rejected",note:"Synthetic acceptance fixture; pending human visual review"}});
  }
  writeFileSync(path,JSON.stringify({...evidence,browser_presets_portraits_crops_overlap_verified:true,
    visible_only_approval_invalidation_verified:true,checksum_bound_local_export_verified:true},null,2));
  console.log("Verified fresh-browser presets, dual previews, rights-guarded portraits/crops, ownership reset, overlap corrections, persistence, selective stale approvals, actual playback/export, contrast and hostile-Origin protection; source/timings unchanged.");
} finally {
  await browser.close();
}
