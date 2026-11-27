import {chromium, expect} from "@playwright/test";

const browser = await chromium.launch();
const page = await browser.newPage({viewport:{width:1440,height:1000}});
const errors = [];
page.on("pageerror", e => errors.push(e.message));
try {
  await page.goto(process.env.REVIEW_URL || "http://127.0.0.1:8765/");
  await expect(page.getByText("Local speech model ready")).toBeVisible();
  expect((await page.context().cookies()).filter(cookie => cookie.name === "review_session")).toEqual([]);
  expect(new URL(page.url()).hash).toBe("");
  await page.getByRole("button", {name:/Local review workflow demonstration/}).click();
  const caption = page.locator(".cue textarea").first();
  const original = "Welcome to this local video review demonstration.";
  const edited = original + ` Edited test fixture ${Date.now()}.`;
  await caption.fill(edited);
  await page.getByRole("button", {name:"Save edits",exact:true}).click();
  await expect(page.getByRole("button", {name:"Saved",exact:true})).toBeVisible();
  await page.getByRole("button", {name:"Reload saved version",exact:true}).click();
  await expect(caption).toHaveValue(edited);
  await caption.fill(original);
  await page.getByRole("button", {name:"Save edits",exact:true}).click();
  await expect(page.getByRole("button", {name:"Saved",exact:true})).toBeVisible();
  await expect(caption).toHaveValue(original);
  await page.getByRole("tab", {name:/^review$/i}).click();
  await expect(page.locator("video")).toHaveCount(2);
  const landscape = page.locator(".artifact").filter({hasText:"Landscape 16:9"}).first();
  const vertical = page.locator(".artifact").filter({hasText:"Vertical 9:16"}).first();
  for (const [container, width, height] of [[landscape,1920,1080],[vertical,1080,1920]]) {
    const video = container.locator("video");
    await expect.poll(async()=>await video.evaluate(el=>el.readyState)).toBeGreaterThan(0);
    const metadata = await video.evaluate(el=>({width:el.videoWidth,height:el.videoHeight,duration:el.duration}));
    expect(metadata.width).toBe(width);expect(metadata.height).toBe(height);
    await video.evaluate(async el=>{el.muted=true;await el.play();});
    await expect.poll(async()=>await video.evaluate(el=>el.currentTime)).toBeGreaterThan(.3);
    await video.evaluate(el=>el.pause());
  }
  await landscape.getByLabel("Review note").fill("Automated browser acceptance of test fixture only");
  await landscape.getByRole("button",{name:"Approve this file"}).click();
  await expect(landscape.locator(".badge")).toHaveText("approved");
  await page.getByRole("button",{name:"Export approved files locally"}).click();
  await expect(page.getByText(/Approved files copied locally/)).toBeVisible();
  await landscape.getByRole("button",{name:"Reject this file"}).click();
  await expect(landscape.locator(".badge")).toHaveText("rejected");
  await expect(page.getByRole("button",{name:"Export approved files locally"})).toBeDisabled();
  await landscape.getByLabel("Safe-area guide").check();
  await page.screenshot({path:process.env.REVIEW_SCREENSHOT,fullPage:true});
  expect(errors).toEqual([]);
  console.log("Browser verified: persisted caption edit, actual A/V playback, approval, export and rejection.");
} catch (error) {
  console.error((await page.locator("body").innerText()).slice(0,5000));
  await page.screenshot({path:process.env.REVIEW_SCREENSHOT,fullPage:true});
  throw error;
} finally {
  await browser.close();
}
