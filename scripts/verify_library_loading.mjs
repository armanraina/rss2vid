import {createRequire} from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
const require=createRequire(new URL("../web/package.json",import.meta.url));
const {chromium,expect}=require("@playwright/test");
const origin=process.argv[2]||"http://127.0.0.1:8777",output=process.argv[3];
if(!output)throw Error("Supply a session evidence directory.");
await fs.mkdir(output,{recursive:true});
const browser=await chromium.launch();
const feed="https://example.org/loading-fixture",title="Saved loading fixture";
const library={shows:[{feed,title,has_artwork:false}],episodes:[{
  identity:"a".repeat(64),feed,title:"A saved episode",duration_us:60000000,status:"new",
  message:"",job_id:null,artifact_id:null,item_id:null,enclosures:[],date:null}],counts:{new:1}};
const reply=(route,data,status=200)=>route.fulfill({status,contentType:"application/json",body:JSON.stringify(data)});
const errors=[];
try{
  const page=await browser.newPage({viewport:{width:1100,height:850}});
  await page.route("**/api/**",route=>{
    const url=new URL(route.request().url());
    if(url.pathname==="/api/library")return route.fallback();
    if(url.pathname==="/api/status")return reply(route,{model_ready:true,speaker_model_ready:true,free_gib:40,tools:{}});
    if(url.pathname==="/api/library/people")return reply(route,{people:[],revision:0});
    if(url.pathname==="/api/library/artwork/resolve")return reply(route,{has_artwork:false,artwork_notice:""});
    return reply(route,{});
  });
  let requests=0,active=0,maxActive=0,release;
  await page.route("**/api/library?**",route=>reply(route,library));
  await page.route("**/api/library",async route=>{
    requests++;active++;maxActive=Math.max(maxActive,active);
    try{
      if(requests===1)return await reply(route,{detail:"Catalog fixture temporarily unavailable"},503);
      await new Promise(resolve=>{release=resolve;});
      return await reply(route,library);
    }finally{active--;}
  });
  page.on("pageerror",error=>errors.push(error.message));
  await page.goto(origin,{waitUntil:"domcontentloaded"});
  const retry=page.getByRole("button",{name:"Retry library",exact:true});
  await expect(retry).toBeVisible();
  await expect(page.getByText("No saved episodes yet. Add or refresh a podcast above.",{exact:true})).toHaveCount(0);
  await expect(page.getByRole("heading",{name:"Episodes 0",exact:true})).toHaveCount(0);
  await retry.click();
  await expect(page.getByRole("button",{name:"Loading library...",exact:true})).toBeDisabled();
  await expect(page.getByRole("status")).toContainText("Loading your saved podcast library");
  await page.waitForTimeout(5500);
  expect(requests).toBe(2);expect(maxActive).toBe(1);
  release();
  await expect(page.getByRole("heading",{name:title,exact:true})).toBeVisible();
  await expect(page.locator(".library-row")).toHaveCount(1);
  await expect(page.getByRole("button",{name:"Retry library",exact:true})).toHaveCount(0);
  // A later poll failure retains the successful list and never becomes a fake empty catalog.
  await page.unroute("**/api/library?**");
  await page.route("**/api/library?**",route=>reply(route,{detail:"Transient poll failure"},503));
  await expect(page.getByRole("button",{name:"Retry library",exact:true})).toBeVisible({timeout:15000});
  await expect(page.locator(".library-row")).toHaveCount(1);
  await page.unroute("**/api/library?**");
  await page.route("**/api/library?**",route=>reply(route,library));
  await page.getByRole("button",{name:"Retry library",exact:true}).click();
  await expect(page.getByRole("button",{name:"Retry library",exact:true})).toHaveCount(0);
  await expect(page.locator(".library-row")).toHaveCount(1);
  expect(errors).toEqual([]);
  await page.screenshot({path:path.join(output,"library-retry-recovered.png"),fullPage:true});
  await fs.writeFile(path.join(output,"evidence.json"),JSON.stringify({requests,maxActive,initialFailureRecovered:true,
    loadedCatalogRetained:true,errors},null,2));
}finally{await browser.close();}
