import {createRequire} from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
const require=createRequire(new URL("../web/package.json",import.meta.url));
const {chromium,expect}=require("@playwright/test");
const origin=process.argv[2]||"http://127.0.0.1:8778",output=process.argv[3];
if(!output)throw Error("Supply a synthetic evidence directory.");
await fs.mkdir(output,{recursive:true});
const browser=await chromium.launch();
try{
  const page=await browser.newPage({viewport:{width:1100,height:950},locale:"en-US"});
  const calls=[],errors=[];
  let releaseStartup,releaseStorage,reads=0;
  const base={model_ready:true,speaker_model_ready:true,speaker_model_error:"",error:"",free_gib:40,tools:{}};
  const usage={state:"complete",bytes:1.5*1024**3,files:8,excluded_links:1,errors:0,limited:false,measured_at:Date.now()/1000,cached:false};
  const scenarios=[
    {...usage},
    {...usage,state:"partial",bytes:512,reason:"Some entries changed during the bounded scan."},
    {...usage,state:"unavailable",bytes:null,reason:"Managed data folder could not be measured."},
    {...usage,bytes:1.5*1024**4,cached:true},
    {...usage,bytes:0},
    {...usage,bytes:1024},
    {...usage,bytes:1024**2},
  ];
  await page.route("**/api/**",route=>{
    const url=new URL(route.request().url());
    if(url.pathname==="/api/library")return route.fulfill({json:{shows:[],episodes:[],counts:{}}});
    if(url.pathname==="/api/status")return route.fallback();
    throw Error(`Unexpected fixture request: ${url.pathname}`);
  });
  await page.route("**/api/status**",async route=>{
    const url=new URL(route.request().url()),storage=url.searchParams.get("storage")==="true";
    calls.push(storage?"storage":"plain");
    if(!storage){
      await new Promise(resolve=>{releaseStartup=resolve;});
      return route.fulfill({json:base});
    }
    const index=reads++;
    if(index===0)await new Promise(resolve=>{releaseStorage=resolve;});
    return route.fulfill({json:{...base,free_bytes:index===2?null:512*1024**3,storage:scenarios[index]}});
  });
  page.on("pageerror",error=>errors.push(error.message));
  await page.goto(origin,{waitUntil:"domcontentloaded"});
  await expect.poll(()=>calls).toEqual(["plain"]);
  const summary=page.getByText("Local setup and diagnostics",{exact:true});
  await summary.click();
  await expect.poll(()=>calls).toEqual(["plain","storage"]);
  await expect(page.getByRole("button",{name:"Check local setup",exact:true})).toBeDisabled();
  await summary.click();await summary.click();
  expect(calls).toEqual(["plain","storage"]);
  releaseStorage();
  const line=page.locator(".storage-summary");
  await expect(line).toContainText("Studio data: 1.5 GiB");
  await expect(line).toContainText("Drive free: 512 GiB");
  releaseStartup();
  await expect(line).toContainText("Drive free: 512 GiB");
  await page.waitForTimeout(5500);
  expect(calls).toEqual(["plain","storage"]);
  await expect(line).toContainText("Drive free: 512 GiB");
  const refresh=page.getByRole("button",{name:"Check local setup",exact:true});
  await refresh.click();
  await expect(line).toContainText("512 B (partial estimate)");
  await expect(page.getByText("Some entries changed during the bounded scan.",{exact:true})).toBeVisible();
  await refresh.click();
  await expect(line).toContainText("Studio data: unavailable");
  await expect(line).toContainText("Drive free: unavailable");
  await expect(line).not.toContainText("0 B");
  await refresh.click();
  await expect(line).toContainText("1.5 TiB");
  await expect(page.getByText(/Cached measurement/)).toBeVisible();
  await page.screenshot({path:path.join(output,"storage-desktop.png"),fullPage:true});
  await refresh.click();await expect(line).toContainText("Studio data: 0 B");
  await refresh.click();await expect(line).toContainText("Studio data: 1 KiB");
  await refresh.click();await expect(line).toContainText("Studio data: 1 MiB");
  await expect(page.getByText(/installation\/runtime files outside/)).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  await line.scrollIntoViewIfNeeded();
  await page.screenshot({path:path.join(output,"storage-mobile.png"),fullPage:true});
  expect(errors).toEqual([]);
  await fs.writeFile(path.join(output,"evidence.json"),JSON.stringify({on_demand_only:true,
    no_polling_scan:true,stale_startup_does_not_overwrite:true,partial_unavailable_and_zero_distinguished:true,
    units:["B","KiB","MiB","GiB","TiB"],calls,errors},null,2));
}finally{await browser.close();}
