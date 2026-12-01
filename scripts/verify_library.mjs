import {createRequire} from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
const require=createRequire(new URL("../web/package.json",import.meta.url));
const {chromium,expect}=require("@playwright/test");
const origin=process.argv[2]||"http://127.0.0.1:8777";
const output=process.argv[3];
if(!output)throw Error("Supply a session evidence directory.");
await fs.mkdir(output,{recursive:true});
const browser=await chromium.launch();
const status={model_ready:true,speaker_model_ready:true,error:"",speaker_model_error:"",free_gib:40,tools:{}};
const reply=(route,data,code=200)=>route.fulfill({status:code,contentType:"application/json",body:JSON.stringify(data)});
const errors=[],requests=[];
try{
  const page=await browser.newPage({viewport:{width:1440,height:1100}});
  const marker=await page.request.get(`${origin}/api/verification-fixture`);
  expect(marker.ok()).toBe(true);
  expect(await marker.json()).toEqual({synthetic_fixture:"rss2vid-library-v1"});
  page.on("pageerror",error=>errors.push(error.message));
  page.on("request",request=>{
    const url=new URL(request.url());
    if(url.pathname.startsWith("/api/"))requests.push({path:url.pathname,method:request.method()});
    if(request.method()==="POST"&&/\/youtube\/.*(upload|connect)/.test(url.pathname))
      throw Error("Verification must not connect or transfer media.");
  });
  await page.route("**/api/status",route=>reply(route,status));
  const start=performance.now();
  await page.goto(origin,{waitUntil:"domcontentloaded"});
  await expect(page.getByRole("heading",{name:"Studio verification fixture",exact:true})).toBeVisible();
  await expect(page.locator(".library-row")).toHaveCount(6);
  const readyMs=Math.round(performance.now()-start);
  let library=await (await page.request.get(`${origin}/api/library`)).json();
  expect(library.shows[0].title).toBe("Studio verification fixture");
  expect(library.episodes.every(row=>row.feed==="https://example.org/studio-verification/rss")).toBe(true);
  if(!library.episodes.some(row=>row.status==="held")){
    const guest=library.episodes.find(row=>row.title==="A new guest needs a match");
    const job=await (await page.request.get(`${origin}/api/jobs/${guest.job_id}?editor=true`)).json();
    const response=await page.request.patch(`${origin}/api/jobs/${guest.job_id}`,{headers:{Origin:origin},
      data:{revision:job.revision,speakers:job.speakers.map(speaker=>({...speaker,name:"",confirmed:false,
        portrait:"",portrait_confirmed:false,person_id:"",not_main:false}))}});
    expect(response.ok()).toBe(true);
    await page.reload({waitUntil:"domcontentloaded"});
    library=await (await page.request.get(`${origin}/api/library`)).json();
  }
  const approved=library.episodes.find(row=>row.title==="Hosts-only conversation / synthetic fixture");
  const held=library.episodes.find(row=>row.status==="held");
  expect(approved).toBeTruthy();expect(held).toBeTruthy();
  expect(new Set(library.episodes.map(row=>row.identity)).size).toBe(6);
  await page.screenshot({path:path.join(output,"library-desktop.png"),fullPage:true});

  // The actual saved catalog powers both single and multiple local preparation.
  let preparation;
  await page.route("**/api/library/prepare",async route=>{
    preparation=route.request().postDataJSON();return reply(route,{items:[]});
  });
  await page.getByRole("button",{name:"Select episodes",exact:true}).click();
  for(const row of library.episodes.slice(0,2))await page.getByRole("checkbox",{name:`Select ${row.title}`,exact:true}).check();
  await page.getByRole("button",{name:"Prepare 2 episodes locally",exact:true}).click();
  await page.getByRole("button",{name:"Start local preparation",exact:true}).click();
  expect(preparation.identities.length).toBe(2);expect(preparation.feed).toBe(approved.feed);
  await expect(page.getByText(/2 episodes selected for local preparation/)).toBeVisible();
  const single=library.episodes.find(row=>row.title==="Prepared episode awaiting full review");
  await page.getByRole("button",{name:"Select episodes",exact:true}).click();
  await page.getByRole("checkbox",{name:`Select ${single.title}`,exact:true}).check();
  await page.getByRole("button",{name:"Prepare episode locally",exact:true}).click();
  await page.getByRole("button",{name:"Start local preparation",exact:true}).click();
  expect(preparation.identities).toEqual([single.identity]);
  await expect(page.getByRole("heading",{name:single.title,exact:true})).toBeVisible();
  await page.getByRole("button",{name:"Back to episode library",exact:true}).click();
  await page.unroute("**/api/library/prepare");

  const approvedRow=page.locator(".library-row").filter({has:page.getByRole("heading",{name:approved.title,exact:true})});
  await approvedRow.getByRole("button",{name:approved.version_check_required?"Review saved video":"Open approved video",exact:true}).click();
  await expect(page.getByRole("heading",{name:approved.title,exact:true})).toBeVisible();
  const movie=page.locator(".primary-preview video");
  await expect(movie).toHaveAttribute("src",`/api/artifacts/${approved.artifact_id}/video.mp4`);
  await movie.scrollIntoViewIfNeeded();
  await movie.evaluate(async video=>{video.muted=true;await video.play();});
  await expect.poll(()=>movie.evaluate(video=>video.currentTime),{timeout:15000}).toBeGreaterThan(.1);
  const decoded=await movie.evaluate(video=>({width:video.videoWidth,height:video.videoHeight,time:video.currentTime}));
  expect(decoded.width/decoded.height).toBeCloseTo(16/9,2);
  await movie.evaluate(video=>video.pause());
  await page.screenshot({path:path.join(output,"episode-desktop.png"),fullPage:true});
  await page.getByRole("button",{name:"Export full episode locally",exact:true}).click();
  await expect(page.getByRole("link",{name:"Download the reviewed MP4",exact:true})).toBeVisible();
  await page.getByRole("button",{name:"Episode adjustments",exact:true}).click();
  await page.getByText("Precise timing and voice correction",{exact:true}).click();
  await expect(page.getByRole("button",{name:"Merge duplicate voice",exact:true})).toBeDisabled();
  await page.getByRole("checkbox",{name:"Show caption timing controls",exact:true}).check();
  await expect(page.getByLabel("Start seconds",{exact:true}).first()).toBeVisible();
  await page.getByRole("button",{name:"Episode adjustments",exact:true}).click();

  const wrong=await browser.newPage();
  await wrong.route("**/api/library/settings?**",async route=>{
    const response=await route.fetch(),data=await response.json();
    return reply(route,{...data,destination:{revision:1,channel_id:"expected-fixture",channel_title:"Expected fixture channel"}});
  });
  await wrong.route("**/api/youtube/status",route=>reply(route,{configured:true,
    channel:{id:"other-fixture",title:"Other fixture channel"},message:""}));
  await wrong.route("**/api/youtube/artifacts/*",route=>reply(route,{transfer:null}));
  await wrong.goto(`${origin}/#episode=${approved.job_id}&output=episode`);
  await wrong.getByRole("button",{name:"Upload to Expected fixture channel",exact:true}).click();
  await expect(wrong.getByText(/This podcast is assigned to Expected fixture channel/)).toBeVisible();
  await expect(wrong.getByRole("button",{name:/^Confirm upload/})).toHaveCount(0);
  await expect(wrong.getByRole("button",{name:"Export full episode locally",exact:true})).toBeEnabled();
  await wrong.close();

  // Reels approval/export are real, separate and scoped to the exact vertical file.
  await page.getByRole("button",{name:/^Reels Instagram/}).click();
  await expect(page.getByRole("heading",{name:"Reels · Instagram local export",exact:true})).toBeVisible();
  const vertical=page.locator(".reel-card video").first();
  await expect(vertical).toBeVisible();
  await vertical.evaluate(async video=>{video.muted=true;await video.play();});
  await expect.poll(()=>vertical.evaluate(video=>video.currentTime),{timeout:15000}).toBeGreaterThan(.1);
  const verticalSize=await vertical.evaluate(video=>({width:video.videoWidth,height:video.videoHeight}));
  expect(verticalSize).toEqual({width:1080,height:1920});
  await vertical.evaluate(video=>video.pause());
  if(await page.getByRole("button",{name:"Export this reel for Instagram · local only",exact:true}).isEnabled())
    await page.getByRole("button",{name:"Reject this final",exact:true}).click();
  await expect(page.getByRole("button",{name:"Export this reel for Instagram · local only",exact:true})).toBeDisabled();
  await page.getByRole("checkbox",{name:/I watched this exact final video/}).check();
  await page.getByRole("button",{name:"Approve this reel only",exact:true}).click();
  await expect(page.getByRole("button",{name:"Export this reel for Instagram · local only",exact:true})).toBeEnabled();
  await page.getByRole("button",{name:"Export this reel for Instagram · local only",exact:true}).click();
  await expect(page.getByRole("link",{name:"Download the exported MP4",exact:true})).toBeVisible();
  await page.screenshot({path:path.join(output,"reels-desktop.png"),fullPage:true});
  const afterReel=await (await page.request.get(`${origin}/api/jobs/${approved.job_id}?editor=true`)).json();
  expect(afterReel.artifacts.find(artifact=>artifact.id===approved.artifact_id).decision).toBe("approved");
  await page.getByRole("button",{name:"Back to episode library",exact:true}).click();

  // This fixture has no hosts; saving permission changes no episodes.
  await page.getByRole("button",{name:"People",exact:true}).click();
  const matching=page.getByRole("checkbox",{name:"Recognize hosts automatically",exact:true});
  await expect(matching).toBeVisible();
  const saveRecognition=async enabled=>{
    if(await matching.isChecked()===enabled)return;
    const [response]=await Promise.all([page.waitForResponse(response=>
      response.request().method()==="POST"&&new URL(response.url()).pathname==="/api/shows/hosts/recognition"),
      matching.click()]);
    expect(response.ok()).toBe(true);
    await expect(matching).toBeChecked({checked:enabled});
  };
  await saveRecognition(false);
  const before=await (await page.request.get(`${origin}/api/jobs?summary=true`)).json();
  await saveRecognition(true);
  await page.reload({waitUntil:"domcontentloaded"});
  await page.getByRole("button",{name:"People",exact:true}).click();
  await expect(matching).toBeChecked();
  const after=await (await page.request.get(`${origin}/api/jobs?summary=true`)).json();
  expect(after).toEqual(before);
  await saveRecognition(false);
  await page.screenshot({path:path.join(output,"people-desktop.png"),fullPage:true});

  // A held episode can be corrected without touching other jobs or inventing attendance.
  await page.getByRole("button",{name:"Episodes",exact:true}).click();
  await page.getByRole("combobox",{name:"Show episodes",exact:true}).selectOption("attention");
  const heldRow=page.locator(".library-row").filter({has:page.getByRole("heading",{name:held.title,exact:true})});
  await heldRow.getByRole("button",{name:"Match voices",exact:true}).click();
  await expect(page.getByRole("button",{name:"Review voices",exact:true})).toBeVisible();
  await expect(page.getByRole("complementary",{name:"Next episode action",exact:true})).toHaveCount(0);
  for(const [name,label] of [["Ari","Speaker 1"],["Bo","Speaker 2"]]){
    const button=page.getByRole("button",{name:`Assign ${name} to ${label}`,exact:true});
    if(!await button.isVisible()){
      const search=page.getByRole("region",{name:`Unmatched ${label}`,exact:true}).locator(".saved-person-search");
      await search.locator("summary").click();
      await search.getByLabel("Search saved people",{exact:true}).fill(name);
    }
    await expect(button).toBeVisible();await button.click();
  }
  await expect(page.getByRole("heading",{name:"Ready to prepare full video",exact:true})).toBeVisible({timeout:15000});
  await page.getByRole("button",{name:"Back to episode library",exact:true}).click();
  await page.getByRole("combobox",{name:"Show episodes",exact:true}).selectOption("all");

  // Show/app settings are explicit and readable; local work requires no account.
  await page.getByRole("button",{name:"Settings",exact:true}).click();
  await expect(page.getByRole("heading",{name:"Podcast settings",exact:true})).toBeVisible();
  await expect(page.getByText(/No YouTube destination selected/).first()).toBeVisible();
  await expect(page.getByLabel("Original audio",{exact:true})).toHaveValue("original");
  await page.getByText("Private-publishing policy and recovery",{exact:true}).click();
  await expect(page.getByRole("button",{name:"Check policy channel",exact:true})).toBeDisabled();
  await expect(page.getByRole("heading",{name:"Episode queue",exact:true})).toHaveCount(0);
  await page.getByText("Private-publishing policy and recovery",{exact:true}).click();
  const settingsUrl=`${origin}/api/library/settings?scope=show&feed=${encodeURIComponent(approved.feed)}`;
  const oldSettings=await (await page.request.get(settingsUrl)).json();
  const concurrent=await page.request.post(`${origin}/api/library/settings`,{headers:{Origin:origin},
    data:{scope:"show",feed:approved.feed,revision:oldSettings.revision,values:{accent:oldSettings.values.accent}}});
  expect(concurrent.ok()).toBe(true);
  const waveform=page.getByRole("checkbox",{name:"Waveform",exact:true});
  await waveform.click();
  await expect(page.getByText(/Production settings changed; reload before saving/)).toBeVisible();
  await page.getByRole("button",{name:"Reload saved settings",exact:true}).click();
  await expect(page.getByLabel("Accent",{exact:true})).toHaveValue(oldSettings.values.accent);
  const currentSettings=await (await page.request.get(settingsUrl)).json();
  expect(currentSettings.values.waveform).toBe(oldSettings.values.waveform);
  const restored=await page.request.post(`${origin}/api/library/settings`,{headers:{Origin:origin},
    data:{scope:"show",feed:approved.feed,revision:currentSettings.revision,
      values:{accent:oldSettings.overrides.accent??null}}});
  expect(restored.ok()).toBe(true);
  await page.reload({waitUntil:"domcontentloaded"});
  await page.getByRole("button",{name:"Settings",exact:true}).click();
  await expect(page.getByRole("heading",{name:"Podcast settings",exact:true})).toBeVisible();
  await page.screenshot({path:path.join(output,"settings-desktop.png"),fullPage:true});
  await page.getByRole("button",{name:"App defaults",exact:true}).click();
  await expect(page.getByRole("heading",{name:"App defaults",exact:true})).toBeVisible();
  await page.getByRole("button",{name:"Episodes",exact:true}).click();
  await page.setViewportSize({width:390,height:844});
  await page.screenshot({path:path.join(output,"library-mobile.png"),fullPage:true});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
  await page.keyboard.press("Tab");
  expect(await page.evaluate(()=>document.activeElement?.tagName)).not.toBe("BODY");

  // Setup requests cannot gate initial interactive navigation.
  const slow=await browser.newPage();
  let release;
  const gate=new Promise(resolve=>release=resolve);
  await slow.route("**/api/status",async route=>{await gate;return reply(route,status);});
  await slow.route(/\/api\/library(?:\?.*)?$/,async route=>{await gate;return reply(route,library);});
  await slow.goto(origin,{waitUntil:"domcontentloaded"});
  await expect(slow.getByRole("button",{name:"Add podcast",exact:true})).toBeEnabled({timeout:1500});
  await slow.getByRole("button",{name:"Add podcast",exact:true}).click();
  await expect(slow.getByLabel("Podcast RSS URL",{exact:true})).toBeEnabled();
  release();await slow.close();
  expect(errors).toEqual([]);
  expect(requests.some(request=>/youtube.*upload/.test(request.path)&&request.method==="POST")).toBe(false);
  const result={ready_ms:readyMs,encoded_landscape:decoded,encoded_vertical:verticalSize,
    scenarios:["stable unified catalog","one/many preparation","actual primary MP4","full-only export","wrong-channel transfer blocked",
      "independent exact Reel approval/export","single host permission persistence with read-only browsing","held voice correction",
      "account-free settings","guarded concurrent settings save","scoped policy recovery without competing queue",
      "optional precise controls","mobile keyboard/overflow","interactive pending startup"],errors};
  await fs.writeFile(path.join(output,"browser-evidence.json"),JSON.stringify(result,null,2));
  console.log(JSON.stringify(result,null,2));
}finally{await browser.close();}
