import {chromium, expect} from "@playwright/test";
import {readFileSync, writeFileSync} from "node:fs";
import {createHash} from "node:crypto";

const evidencePath = process.env.SPEAKER_EVIDENCE;
if (!evidencePath || !process.env.SPEAKER_SCREENSHOT) throw new Error("Provide fixture evidence and screenshot paths");
const evidence = JSON.parse(readFileSync(evidencePath,"utf8"));
const base = process.env.REVIEW_URL || "http://127.0.0.1:8765";
const browser = await chromium.launch();
const page = await browser.newPage({viewport:{width:1440,height:1000}});
const errors=[];
page.on("pageerror",error=>errors.push(error.message));
page.on("dialog",dialog=>dialog.accept());
const getJob = async () => (await page.request.get(`${base}/api/jobs/${evidence.job_id}`)).json();
const timings = job => job.cues.map(c=>[c.start_us,c.end_us,c.text]);
async function save() {
  await page.getByRole("button",{name:"Save edits",exact:true}).click();
  await expect(page.getByRole("button",{name:"Saved",exact:true})).toBeVisible();
}
async function openFixture() {
  await page.goto(base);
  await page.getByRole("button",{name:new RegExp(evidence.title)}).first().click();
  await page.getByRole("tab",{name:"speakers",exact:true}).click();
}
try {
  await openFixture();
  const before=await getJob();
  if (!before.speakers.length) await page.getByRole("button",{name:"Detect speakers locally",exact:true}).click();
  await expect.poll(async()=>(await getJob()).speakers.length,{timeout:90000}).toBe(2);
  await expect(page.locator(".speaker-card")).toHaveCount(2);
  const detected=await getJob();
  expect(timings(detected)).toEqual(timings(before));
  const majority=evidence.expected_spans.map(span=>{
    const scores={};
    for (const turn of detected.speaker_turns) scores[turn.speaker_id]=(scores[turn.speaker_id]||0)+
      Math.max(0,Math.min(span.end_us,turn.end_us)-Math.max(span.start_us,turn.start_us));
    return Object.keys(scores).sort((a,b)=>scores[b]-scores[a])[0];
  });
  expect(majority[0]).toBe(majority[2]);expect(majority[1]).toBe(majority[3]);
  expect(majority[0]).not.toBe(majority[1]);
  for (const [i,group] of detected.speakers.entries()) {
    await page.getByLabel(`Name for ${group.label}`,{exact:true}).fill(`Fixture voice ${i+1} editing`);
    await page.getByLabel(`Name for ${group.label}`,{exact:true}).fill(`Fixture voice ${i+1}`);
    await page.getByLabel(`I listened and confirmed ${group.label}'s name`,{exact:true}).check();
  }
  await save();
  const named=await getJob();
  for (const group of named.speakers) {
    const cues=named.cues.filter(c=>c.speaker_id===group.id);
    expect(cues.length).toBeGreaterThan(0);
    expect(cues.every(c=>c.speaker===group.name && c.confirmed)).toBe(true);
  }
  await openFixture();
  const group=named.speakers.find(s=>s.id===majority[0]);
  const other=named.speakers.find(s=>s.id===majority[1]);
  await expect(page.getByLabel(`Name for ${group.label}`,{exact:true})).toHaveValue(group.name);
  const sample=named.speaker_summaries.find(s=>s.id===group.id).samples[0];
  await page.getByRole("button",{name:`Play ${group.label} sample 1`,exact:true}).click();
  const audio=page.locator("audio");
  await expect.poll(async()=>audio.evaluate(el=>el.currentTime)).toBeGreaterThan(sample.start_us/1e6+.1);
  await expect.poll(async()=>audio.evaluate(el=>el.paused),{timeout:10000}).toBe(true);
  expect(await audio.evaluate(el=>el.currentTime)).toBeLessThan(sample.end_us/1e6+.6);
  await page.getByLabel("Show speaker turns",{exact:true}).selectOption("all");
  async function assign(index,identity) {
    await page.getByLabel(`Speaker for turn ${index+1}`,{exact:true}).selectOption(identity);
    await expect.poll(async()=>(await getJob()).speaker_turns[index].speaker_id).toBe(identity);
    await expect(page.getByText("Turn reassigned locally.",{exact:true})).toBeVisible();
  }
  await assign(0,"");
  await assign(0,detected.speaker_turns[0].speaker_id);
  await page.getByLabel(`Merge ${group.label} into`,{exact:true}).selectOption(other.id);
  await page.getByRole("button",{name:`Merge ${group.label}`,exact:true}).click();
  await expect(page.locator(".speaker-card")).toHaveCount(1);
  await page.getByRole("button",{name:"Add anonymous speaker for a correction",exact:true}).click();
  await save();
  const added=(await getJob()).speakers.find(s=>s.id!==other.id);
  await page.getByLabel(`Name for ${added.label}`,{exact:true}).fill(group.name);
  await page.getByLabel(`I listened and confirmed ${added.label}'s name`,{exact:true}).check();
  await save();
  await page.getByLabel("Show speaker turns",{exact:true}).selectOption("all");
  for (const [i,turn] of detected.speaker_turns.entries()) {
    if (turn.speaker_id===group.id) await assign(i,added.id);
  }
  const corrected=await getJob();
  expect(timings(corrected)).toEqual(timings(before));
  expect(corrected.speakers).toHaveLength(2);
  await page.getByRole("tab",{name:"transcript",exact:true}).click();
  await expect(page.getByText("I listened and confirmed this name",{exact:true})).toHaveCount(0);
  await page.getByLabel("Speaker for caption 2",{exact:true}).selectOption(other.id);
  await page.getByRole("button",{name:"Merge next",exact:true}).first().click();
  await save();
  const mergedCaptions=await getJob();
  expect(mergedCaptions.cues[0].speaker_id).toBe("");
  expect(mergedCaptions.cues[0].speaker_warning).toContain("different speakers");
  const restored=await page.request.patch(`${base}/api/jobs/${evidence.job_id}`,{
    headers:{Origin:base},data:{revision:mergedCaptions.revision,cues:corrected.cues}});
  expect(restored.ok()).toBe(true);
  expect(timings(await getJob())).toEqual(timings(before));
  const source=await page.request.get(`${base}/api/jobs/${evidence.job_id}/source`);
  expect(source.ok()).toBe(true);
  expect(createHash("sha256").update(await source.body()).digest("hex")).toBe(evidence.source_hash);
  await openFixture();
  expect(errors).toEqual([]);
  await page.locator(".speaker-grid").screenshot({path:process.env.SPEAKER_SCREENSHOT});
  writeFileSync(evidencePath,JSON.stringify({...evidence,recurring_voices_consistent:true,
    groups:corrected.speakers.length,turns:corrected.speaker_turns.length,
    prepared_for_browser_detection:false,
    browser_detect_samples_names_merge_reassign_verified:true,mixed_caption_merge_verified:true,
    native_detected_groups:detected.speakers.length},null,2));
  console.log("Verified: actual local detection, recurring voices, bounded samples, global names, reload, Unknown/reassignment, merge/add correction and mixed-caption merge; source checksum and caption timings unchanged.");
} finally {
  await browser.close();
}
