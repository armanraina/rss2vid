import {createRequire} from "node:module";
import {mkdirSync, writeFileSync} from "node:fs";
import {resolve} from "node:path";

const require = createRequire(new URL("../web/package.json", import.meta.url));
const {chromium, expect} = require("@playwright/test");
const base = process.argv[2] || "http://127.0.0.1:8792";
const output = resolve(".rss2vid", "audio-default-ui");
mkdirSync(output, {recursive:true});
const browser = await chromium.launch();
const page = await browser.newPage({viewport:{width:1440,height:1100}});
const errors = [];
page.on("pageerror", error=>errors.push(error.message));
try {
  await page.goto(base);
  const project = page.locator(".projects button").filter({hasText:"Cleanup timing fixture"});
  await expect(project).toHaveCount(1);
  await project.click();
  await expect(page.getByLabel("Show audio default", {exact:true})).toHaveValue("light");
  await expect(page.getByLabel("Episode audio", {exact:true})).toHaveValue("inherit");
  const job = await page.evaluate(async()=>{
    const jobs=await (await fetch("/api/jobs")).json();
    if(jobs.length!==1 || jobs[0].episode.guid!=="synthetic-only" || jobs[0].duration_us!==20_000_000)
      throw new Error("Run this verifier only against the isolated 20-second synthetic fixture, never user data.");
    return jobs.find(item=>item.title==="Cleanup timing fixture");
  });
  const getJob = ()=>page.evaluate(async id=>(await fetch(`/api/jobs/${id}`)).json(),job.id);
  const count = job.tasks?.length || 0;
  await page.getByLabel("Episode audio", {exact:true}).selectOption("original");
  await expect.poll(async()=>(await getJob()).audio_mode).toBe("original");
  await expect(page.getByRole("status",{name:"Effective render audio"})).toContainText("Original audio");
  await page.reload();
  await page.locator(".projects button").filter({hasText:"Cleanup timing fixture"}).click();
  await expect(page.getByLabel("Episode audio", {exact:true})).toHaveValue("original");
  await page.getByLabel("Show audio default", {exact:true}).selectOption("original");
  await expect.poll(async()=>(await getJob()).audio_settings.show_mode).toBe("original");
  await expect(page.getByLabel("Episode audio", {exact:true})).toHaveValue("original");
  await page.getByLabel("Show audio default", {exact:true}).selectOption("light");
  await expect.poll(async()=>(await getJob()).audio_settings.show_mode).toBe("light");
  await expect(page.getByRole("status",{name:"Effective render audio"})).toContainText("Original audio");
  await page.getByLabel("Episode audio", {exact:true}).selectOption("inherit");
  await expect.poll(async()=>(await getJob()).audio_mode).toBe("inherit");
  await expect(page.getByRole("status",{name:"Effective render audio"})).toContainText("Light noise reduction and leveling");
  // Recover the episode override from the same local autosave backup used for all edits.
  await page.evaluate(value=>{
    localStorage.setItem(`rss2vid:draft:${value.id}`,JSON.stringify({
      id:value.id,revision:value.revision,fields:{title:value.title,language:value.language,
        cues:value.cues,clips:value.clips,brand:value.brand,speakers:value.speakers,
        visual:value.visual,audio_mode:"original"}}));
  },await getJob());
  await page.reload();
  await page.locator(".projects button").filter({hasText:"Cleanup timing fixture"}).click();
  await expect.poll(async()=>(await getJob()).audio_mode).toBe("original");
  await expect(page.getByLabel("Episode audio", {exact:true})).toHaveValue("original");
  await page.getByLabel("Episode audio", {exact:true}).selectOption("inherit");
  await expect.poll(async()=>(await getJob()).audio_mode).toBe("inherit");
  const updated=await getJob();
  expect(updated.source_hash).toBe(job.source_hash);
  expect(updated.tasks.length).toBe(count);
  expect(errors).toEqual([]);
  await page.getByRole("heading",{name:"Render audio"}).scrollIntoViewIfNeeded();
  await page.screenshot({path:resolve(output,"audio-controls.png"),fullPage:false});
  writeFileSync(resolve(output,"verification.json"),JSON.stringify({
    synthetic_fixture:true,show_default:"light",episode_mode:updated.audio_mode,
    effective_mode:updated.audio_settings.effective_mode,
    persisted_override:true,show_changes_preserve_override:true,recovered_draft:true,
    source_unchanged:true,no_render_enqueued:true,console_errors:errors},null,2));
  console.log("Audio controls: inheritance, override, autosave recovery, reload and no automatic renders passed.");
} finally {
  await browser.close();
}
