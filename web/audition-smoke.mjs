import {chromium,expect} from "@playwright/test";
import {readFileSync,writeFileSync} from "node:fs";
import {join} from "node:path";

const root=process.env.STUDIO_DATA;
if(!root)throw new Error("STUDIO_DATA must point to the isolated synthetic fixture.");
const fixture=JSON.parse(readFileSync(join(root,"studio-verification.json"),"utf8"));
if(!fixture.synthetic_fixture)throw new Error("Do not test auditions on user data.");
const base=process.env.REVIEW_URL || "http://127.0.0.1:8766";
const browser=await chromium.launch();
const page=await browser.newPage({viewport:{width:1440,height:1050}});
const errors=[];
page.on("pageerror",error=>errors.push(error.message));
try {
  const prepared=await (await page.request.get(`${base}/api/jobs/${fixture.job_id}`)).json();
  expect(prepared.id).toBe(fixture.job_id);
  const chosen=prepared.speaker_summaries.find(s=>s.id===fixture.ids[0]).samples.at(-1);
  await page.goto(base);
  await page.locator("nav.projects button").filter({hasText:prepared.title}).click();
  const card=page.locator(".speaker-card").filter({has:page.getByLabel("Name for Speaker 1",{exact:true})});
  const button=card.getByRole("button",{name:/^Play Speaker 1 sample/}).last();
  await button.scrollIntoViewIfNeeded();
  await expect.poll(()=>page.locator(".source-player audio").evaluate(a=>a.readyState>=2&&!a.seeking)).toBe(true);
  const before=await page.locator(".source-player audio").evaluate(audio=>audio.currentTime);
  const start=await page.getByLabel("Sample start",{exact:true}).inputValue();
  const scroll=await page.evaluate(()=>scrollY);
  await page.locator("audio[data-speaker-audition]").evaluate(a=>{
    a.addEventListener("playing",()=>{a.dataset.started=String(performance.now());},{once:true});
  });
  const clickAt=await page.evaluate(()=>performance.now());
  const clock=Date.now();
  await button.click();
  const audio=page.locator("audio[data-speaker-audition]");
  await expect(audio).toHaveCount(1);
  await expect.poll(()=>audio.evaluate(a=>!a.paused&&a.currentTime>.3&&!a.muted&&a.volume>0),{timeout:10000}).toBe(true);
  await expect(button).toBeFocused();
  expect(await page.locator(".source-player audio").evaluate(a=>a.currentTime)).toBe(before);
  expect(await page.getByLabel("Sample start",{exact:true}).inputValue()).toBe(start);
  expect(await page.evaluate(()=>scrollY)).toBe(scroll);
  const latency=Date.now()-clock;
  const startLatency=await audio.evaluate((a,at)=>Number(a.dataset.started)-at,clickAt);
  const duration=await audio.evaluate(a=>a.duration);
  expect(duration).toBeLessThanOrEqual(30);
  await expect.poll(()=>audio.evaluate(a=>a.ended),{timeout:35000}).toBe(true);
  await expect(card.getByRole("status")).toContainText("finished");
  await page.route("**/audition?*",async route=>{await new Promise(resolve=>setTimeout(resolve,600));await route.continue();});
  await button.click();
  await expect(card.getByRole("status")).toContainText("Preparing");
  await card.getByRole("button",{name:"Stop speaker sample",exact:true}).click();
  await expect.poll(()=>audio.evaluate(a=>a.paused)).toBe(true);
  await page.waitForTimeout(800);
  expect(await audio.evaluate(a=>a.paused)).toBe(true);
  await page.unroute("**/audition?*");
  await page.route("**/audition?*",route=>route.fulfill({status:400,contentType:"application/json",
    body:JSON.stringify({detail:"Controlled damaged-source error; restore the original."})}));
  await button.click();
  await expect(card.getByRole("alert")).toContainText("restore the original");
  await page.unroute("**/audition?*");
  await button.click();
  await expect.poll(()=>audio.evaluate(a=>!a.paused&&a.currentTime>.2)).toBe(true);
  const other=page.locator(".speaker-card").filter({has:page.getByLabel("Name for Speaker 2",{exact:true})});
  await other.getByRole("button",{name:/^Play Speaker 2 sample/}).first().click();
  await expect.poll(()=>audio.evaluate(a=>!a.paused&&a.currentTime>.2)).toBe(true);
  await expect(other.getByRole("status")).toContainText("Playing");
  expect(await card.getByRole("status").textContent()).toBe("");
  expect(errors).toEqual([]);
  writeFileSync(join(root,"audition-verification.json"),JSON.stringify({synthetic_fixture:true,
    one_click_advancing:true,excerpt_start_seconds:chosen.start_us/1e6,latency_ms:latency,playing_event_ms:startLatency,duration,
    main_player_and_render_window_unchanged:true,scroll_unchanged:true,
    bounded_eof:true,loading_stop_error_switch:true,errors},null,2));
} finally {await browser.close();}
