import {createRequire} from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
const require=createRequire(new URL("../web/package.json",import.meta.url));
const {chromium,expect}=require("@playwright/test");
const origin=process.argv[2]||"http://127.0.0.1:8777",output=process.argv[3];
if(!output)throw Error("Supply a synthetic screenshot directory.");
await fs.mkdir(output,{recursive:true});
const browser=await chromium.launch();
try {
  const page=await browser.newPage({viewport:{width:1280,height:950}});
  const marker=await page.request.get(`${origin}/api/verification-fixture`);
  expect(await marker.json()).toEqual({synthetic_fixture:"rss2vid-library-v1"});
  const errors=[],images=[];
  page.on("pageerror",error=>errors.push(error.message));
  page.on("response",response=>{if(new URL(response.url()).pathname==="/api/library/artwork")
    images.push({url:response.url(),status:response.status()});});
  await page.goto(origin);
  const picker=page.getByRole("combobox",{name:"Saved podcast",exact:true}),image=page.locator(".podcast-avatar img");
  await expect(page.getByRole("heading",{name:"Studio verification fixture",exact:true})).toBeVisible();
  async function decoded() {
    await expect(image).toHaveCount(1);
    await expect.poll(()=>image.evaluate(img=>img.complete&&img.naturalWidth>0&&img.naturalHeight>0)).toBe(true);
    return image.getAttribute("src");
  }
  const automatic=await decoded();
  await page.locator(".podcast-hero").screenshot({path:path.join(output,"automatic-header.png")});
  await picker.selectOption({label:"Z custom icon fixture"});
  await expect(page.getByRole("heading",{name:"Z custom icon fixture",exact:true})).toBeVisible();
  const custom=await decoded();
  expect(custom).not.toBe(automatic);
  expect(custom).toContain(encodeURIComponent("/custom"));
  await page.locator(".podcast-hero").screenshot({path:path.join(output,"custom-header.png")});
  for(const name of ["Z disabled icon fixture","Z missing icon fixture"]) {
    await picker.selectOption({label:name});
    await expect(page.getByRole("heading",{name,exact:true})).toBeVisible();
    await expect(image).toHaveCount(0);
    await expect(page.locator(".podcast-avatar svg")).toBeVisible();
  }
  await picker.selectOption({label:"Studio verification fixture"});
  expect(await decoded()).toBe(automatic);
  await page.setViewportSize({width:390,height:844});
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  await page.locator(".podcast-hero").screenshot({path:path.join(output,"mobile-header.png")});
  expect(new Set(images.map(image=>image.url)).size).toBeGreaterThanOrEqual(2);
  expect(images.every(image=>image.status===200)).toBe(true);
  expect(errors).toEqual([]);
  const evidence={decoded_automatic:true,decoded_custom:true,disabled_and_missing_neutral:true,
    no_previous_show_image:true,mobile_no_overflow:true,images,errors};
  await fs.writeFile(path.join(output,"evidence.json"),JSON.stringify(evidence,null,2));
  console.log(JSON.stringify(evidence,null,2));
} finally {await browser.close();}
