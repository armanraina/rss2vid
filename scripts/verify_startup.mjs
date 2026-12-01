import {createRequire} from "node:module";
const require=createRequire(new URL("../web/package.json",import.meta.url));
const {chromium,expect}=require("@playwright/test");
const browser=await chromium.launch();
const origin=process.argv[2]||"http://127.0.0.1:8765";
const project={id:"a".repeat(32),title:"Startup fixture",stage:"Selected",duration_us:0};
const status={model_ready:false,speaker_model_ready:false,error:"FFmpeg unavailable",tools:{},free_gib:10};
const reply=(route,data,status=200)=>route.fulfill({status,contentType:"application/json",body:JSON.stringify(data)});
try {
  const page=await browser.newPage();
  const errors=[];
  page.on("pageerror",error=>errors.push(error.message));
  let releaseJobs,releaseStatus;
  const jobsGate=new Promise(resolve=>releaseJobs=resolve),statusGate=new Promise(resolve=>releaseStatus=resolve);
  await page.route("**/api/**",async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==="/api/jobs"){await jobsGate;return reply(route,[project]);}
    if(path==="/api/status"){await statusGate;return reply(route,status);}
    if(path==="/api/youtube/status")return reply(route,{configured:false,channel:null,message:"Fixture only"});
    if(path==="/api/batch")return reply(route,{feeds:[],items:[]});
    throw Error(`Unexpected startup request ${path}`);
  });
  await page.goto(origin,{waitUntil:"domcontentloaded"});
  await expect(page.getByRole("button",{name:"Load episode list",exact:true})).toBeEnabled({timeout:1500});
  await page.getByLabel("RSS feed",{exact:true}).fill("https://example.org/fixture");
  releaseJobs();
  await expect(page.locator(".projects button")).toHaveText("Startup fixtureSelected / 0:00");
  releaseStatus();
  await expect(page.getByText("FFmpeg unavailable",{exact:true})).toBeVisible();
  await page.reload({waitUntil:"domcontentloaded"});
  await expect(page.getByRole("button",{name:"Load episode list",exact:true})).toBeEnabled();
  await page.close();

  const failed=await browser.newPage();
  let failJobs=true,failStatus=true;
  await failed.route("**/api/**",route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==="/api/jobs")return failJobs?reply(route,{detail:"Library fixture unavailable"},503):reply(route,[project]);
    if(path==="/api/status")return failStatus?reply(route,{detail:"Setup fixture unavailable"},503):reply(route,status);
    if(path==="/api/youtube/status")return reply(route,{configured:false,channel:null,message:"Fixture only"});
    if(path==="/api/batch")return reply(route,{feeds:[],items:[]});
    throw Error(`Unexpected failure request ${path}`);
  });
  await failed.goto(origin);
  await expect(failed.getByRole("button",{name:"Load episode list",exact:true})).toBeEnabled();
  await expect(failed.getByText("Library fixture unavailable",{exact:true})).toBeVisible();
  await expect(failed.getByText("Setup fixture unavailable",{exact:true})).toBeVisible();
  failJobs=failStatus=false;
  await failed.getByRole("button",{name:"Retry project list",exact:true}).click();
  await failed.getByRole("button",{name:"Retry setup checks",exact:true}).click();
  await expect(failed.locator(".projects button")).toHaveCount(1);
  await expect(failed.getByText("FFmpeg unavailable",{exact:true})).toBeVisible();
  await failed.close();

  const slow=await browser.newPage();
  let active=0,peak=0,calls=0;
  await slow.route("**/api/**",async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==="/api/jobs"){
      expect(new URL(route.request().url()).searchParams.get("summary")).toBe("true");
      calls++;peak=Math.max(peak,++active);
      await new Promise(resolve=>setTimeout(resolve,3000));
      active--;return reply(route,[project]);
    }
    if(path==="/api/status")return reply(route,status);
    if(path==="/api/youtube/status")return reply(route,{configured:false,channel:null,message:"Fixture only"});
    if(path==="/api/batch")return reply(route,{feeds:[],items:[]});
    throw Error(`Unexpected slow request ${path}`);
  });
  await slow.goto(origin,{waitUntil:"domcontentloaded"});
  await expect(slow.getByRole("button",{name:"Load episode list",exact:true})).toBeEnabled({timeout:1500});
  await expect.poll(()=>calls,{timeout:15000}).toBeGreaterThanOrEqual(3);
  expect(peak).toBe(1);
  await expect.poll(()=>active).toBe(0);
  expect(errors).toEqual([]);
  await slow.close();

  const stuck=await browser.newPage();
  await stuck.route("**/api/**",route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==="/api/status")return;
    if(path==="/api/jobs")return reply(route,[project]);
    if(path==="/api/youtube/status")return reply(route,{configured:false,channel:null,message:"Fixture only"});
    if(path==="/api/batch")return reply(route,{feeds:[],items:[]});
    throw Error(`Unexpected timeout request ${path}`);
  });
  await stuck.goto(origin,{waitUntil:"domcontentloaded"});
  await expect(stuck.getByRole("button",{name:"Load episode list",exact:true})).toBeEnabled({timeout:1500});
  await expect(stuck.getByText(/did not respond within 15 seconds/)).toBeVisible({timeout:18000});
  await expect(stuck.getByRole("button",{name:"Retry setup checks",exact:true})).toBeEnabled();
  await stuck.close();
  console.log("Startup verified: interactive while setup/library pending, missing tools, refresh, independent errors/retry, non-overlapping slow summary polling, bounded unresponsive reads.");
} finally {await browser.close();}
