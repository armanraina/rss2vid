import {createRequire} from "node:module";
import fs from "node:fs/promises";
import path from "node:path";
const require=createRequire(new URL("../web/package.json",import.meta.url));
const {chromium,expect}=require("@playwright/test");
const origin=process.argv[2]||"http://127.0.0.1:8777",output=process.argv[3],before=process.argv[4]==="before";
if(!output)throw Error("Supply a synthetic evidence directory.");
await fs.mkdir(output,{recursive:true});
const browser=await chromium.launch();
try {
  const page=await browser.newPage({viewport:{width:1280,height:1000}});
  const marker=await page.request.get(`${origin}/api/verification-fixture`);
  expect(await marker.json()).toEqual({synthetic_fixture:"rss2vid-library-v1"});
  const original=await (await page.request.get(`${origin}/api/library`)).json();
  const base=original.episodes.find(row=>row.title==="Hosts-only conversation / synthetic fixture");
  expect(base.feed).toBe("https://example.org/studio-verification/rss");
  const editor=await (await page.request.get(`${origin}/api/jobs/${base.job_id}?editor=true`)).json();
  const statuses=["held","review","failed","held","ready","preparing","uploaded","uploading","new"];
  const rows=Array.from({length:46},(_,index)=>{
    const status=statuses[index%statuses.length];
    return {...base,identity:`dense-${index}`,item_id:(index+1).toString(16).padStart(32,"0"),
      job_id:status==="new"?null:base.job_id,status,version_check_required:status==="review",
      releasable:status==="held",retryable:status==="failed",
      failure_kind:status==="failed"?"source":undefined,continue_preparation:index===10,
      episode_number:46-index,episode_header:`Episode ${46-index} · Nov 21, 2026`,
      number_source:"local",duration_us:30*60e6,title:index<4?
        `Housing, public policy and the difficult choices facing growing cities — a deliberately long synthetic conversation ${index+1}`:
        `Synthetic conversation ${index+1}: A clear, readable episode title`,
      message:status==="held"?Array.from({length:9},(_,i)=>`Speaker ${i+1}: listen and confirm this substantial voice or mark it not a main speaker.`).join(" "):
        status==="failed"?"Synthetic source unavailable. Reconnect the local disk before retrying.":
        status==="review"?"Review current final":status==="ready"?"Approved full video":"Preparing locally."};
  });
  const calls=[],errors=[];
  await page.route("**/api/**",async route=>{
    const request=route.request(),url=new URL(request.url()),method=request.method();
    if(url.pathname==="/api/library"&&method==="GET"){
      const counts={};for(const row of rows)counts[row.status]=(counts[row.status]||0)+1;
      return route.fulfill({json:{...original,episodes:rows,counts}});
    }
    if(url.pathname==="/api/library/artwork/resolve"&&method==="POST")
      return route.fulfill({json:original.shows.find(show=>show.feed===base.feed)});
    if(url.pathname==="/api/library/settings"&&method==="GET")
      return route.fulfill({json:{destination:{channel_id:"synthetic-only",channel_title:"Synthetic fixture channel"}}});
    if(url.pathname==="/api/batch/private/preview"&&method==="POST"){
      calls.push({kind:"private_preview"});
      return route.fulfill({json:{channel:{id:"synthetic-only",title:"Synthetic fixture channel"},count:1,
        selection_key:"synthetic-no-transfer",eligible:[{job_id:base.job_id,artifact_id:base.artifact_id,
          title:base.title,version:"synthetic-reviewed-version"}],excluded:[]}});
    }
    if(method==="POST"&&/^\/api\/batch\/[a-f0-9]{32}\/(release|retry)$/.test(url.pathname)){
      const [,id,kind]=url.pathname.match(/\/batch\/([^/]+)\/(release|retry)$/);
      calls.push({kind,id});const row=rows.find(row=>row.item_id===id);
      expect(row).toBeTruthy();row.status="preparing";row.message="Queued by an explicit fixture recovery action.";
      return route.fulfill({json:{status:"queued"}});
    }
    if(method==="POST"&&url.pathname===`/api/jobs/${base.job_id}/preview`)
      return route.fulfill({json:editor});
    if(method!=="GET") {
      calls.push({unexpected:url.pathname});
      return route.fulfill({status:409,json:{detail:"Synthetic verification forbids processing, transfers and stored changes."}});
    }
    return route.continue();
  });
  page.on("pageerror",error=>errors.push(error.message));
  await page.goto(origin);
  const list=page.getByRole("region",{name:"Saved episodes",exact:true}),articles=list.locator(".library-row");
  await expect(articles).toHaveCount(46);
  if(before){
    await expect(articles.first().locator(".row-message")).toBeVisible();
    await page.screenshot({path:path.join(output,"before.png")});
  }else{
    await expect(list.locator('input[type="checkbox"]')).toHaveCount(0);
    await expect(list.locator(".row-message,.local-number,.episode-status")).toHaveCount(0);
    await expect(list.locator(".row-primary")).toHaveCount(46);
    const colorChecks=[];
    for(const theme of ["light","dark"]){
      await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
      const colors=await articles.evaluateAll(rows=>{
        const canvas=document.createElement("canvas"),context=canvas.getContext("2d");
        function rgb(value){context.fillStyle=value;context.fillRect(0,0,1,1);return [...context.getImageData(0,0,1,1).data].slice(0,3);}
        function luminance(channels){return channels.map(c=>c/255).map(c=>c<=.04045?c/12.92:((c+.055)/1.055)**2.4)
          .reduce((sum,c,i)=>sum+c*[.2126,.7152,.0722][i],0);}
        return rows.slice(0,9).map(row=>{
          const button=row.querySelector(".row-primary"),style=getComputedStyle(button),text=rgb(style.color),background=rgb(style.backgroundColor);
          const a=luminance(text),b=luminance(background);
          return {status:row.dataset.status,text:button.textContent,color:text.join(","),contrast:(Math.max(a,b)+.05)/(Math.min(a,b)+.05)};
        });
      });
      expect(colors.filter(color=>color.contrast<4.5)).toEqual([]);
      expect(new Set(colors.map(color=>color.color)).size).toBeGreaterThanOrEqual(6);
      colorChecks.push({theme,colors});
    }
    await page.evaluate(()=>document.documentElement.dataset.theme="light");
    await expect(articles.first().getByRole("heading")).toHaveText(rows[0].title);
    const layout=await articles.evaluateAll(rows=>rows.slice(0,6).map(row=>({
      height:row.getBoundingClientRect().height,actionX:row.querySelector(".row-primary").getBoundingClientRect().right,
      fullTitle:row.querySelector("h3").scrollHeight<=row.querySelector("h3").clientHeight+1})));
    expect(layout.every(row=>row.height<=118&&row.fullTitle)).toBe(true);
    expect(Math.max(...layout.map(row=>row.actionX))-Math.min(...layout.map(row=>row.actionX))).toBeLessThan(2);
    await page.screenshot({path:path.join(output,"after.png")});
    const filter=page.getByRole("combobox",{name:"Show episodes",exact:true});
    await filter.selectOption("attention");
    const attention=rows.filter(row=>["held","failed"].includes(row.status)).length;
    await expect(articles).toHaveCount(attention);
    await page.getByRole("button",{name:"Select episodes",exact:true}).click();
    await expect(list.locator('input[type="checkbox"]:checked')).toHaveCount(0);
    expect(calls).toEqual([]);
    await list.locator('input[type="checkbox"]').first().focus();await page.keyboard.press("Space");
    await expect(page.getByText("1 selected",{exact:true})).toBeVisible();
    await page.getByRole("button",{name:`Select all visible (${attention})`,exact:true}).click();
    await expect(list.locator('input[type="checkbox"]:checked')).toHaveCount(attention);
    expect(calls).toEqual([]);
    await filter.selectOption("review");
    await expect(list.locator('input[type="checkbox"]:checked')).toHaveCount(0);
    await expect(page.getByRole("region",{name:"Selected episodes",exact:true})).toHaveCount(0);
    await list.locator('.library-row[data-status="ready"] input').first().check();
    await page.getByText("Reviewed full videos → private YouTube",{exact:true}).click();
    await page.getByRole("combobox",{name:/Are these episodes made for kids/}).selectOption("no");
    await page.getByRole("button",{name:"Review private transfer selection",exact:true}).click();
    await expect(page.getByRole("button",{name:"Confirm 1 private transfers to Synthetic fixture channel",exact:true})).toBeVisible();
    expect(calls).toEqual([{kind:"private_preview"}]);
    await filter.selectOption("all");
    await expect(page.getByRole("heading",{name:"Review private full-video transfer",exact:true})).toHaveCount(0);
    await expect(list.locator('input[type="checkbox"]:checked')).toHaveCount(0);
    await page.getByRole("button",{name:"Done selecting episodes",exact:true}).click();
    await expect(list.locator('input[type="checkbox"]')).toHaveCount(0);
    await filter.selectOption("all");
    const heldRow=list.locator('.library-row[data-status="held"]').first();
    await heldRow.locator(".row-more").focus();await page.keyboard.press("Enter");
    await expect(heldRow.getByRole("region")).toBeVisible();
    await expect(heldRow.getByText(rows[0].message,{exact:true})).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(heldRow.getByRole("region")).toHaveCount(0);
    await expect(heldRow.locator(".row-more")).toBeFocused();
    await heldRow.locator(".row-more").click();
    await heldRow.getByRole("button",{name:"Recheck resolved episode",exact:true}).click();
    await expect(list.locator('.library-row[data-status="preparing"]').first()).toBeVisible();
    const failedRow=list.locator('.library-row[data-status="failed"]').first();
    await failedRow.locator(".row-more").click();
    await failedRow.getByRole("button",{name:"Retry preparation",exact:true}).click();
    await expect.poll(()=>calls.filter(call=>call.kind==="retry").length).toBe(1);
    expect(calls.filter(call=>call.kind==="release").length).toBe(1);
    expect(calls.some(call=>call.unexpected)).toBe(false);
    const closeDetails=list.getByRole("button",{name:"Close episode details",exact:true});
    for(let i=await closeDetails.count();i>0;i--)await closeDetails.first().click();
    await page.setViewportSize({width:390,height:844});await page.evaluate(()=>window.scrollTo(0,0));
    await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1)).toBe(true);
    await expect(articles.first().getByRole("heading")).toHaveText(rows[0].title);
    await expect(articles.first().getByRole("heading")).toBeVisible();
    expect(await articles.first().getByRole("heading").evaluate(title=>
      title.scrollHeight<=title.clientHeight+1&&title.scrollWidth<=title.clientWidth+1)).toBe(true);
    await page.screenshot({path:path.join(output,"mobile.png")});
    await page.getByRole("button",{name:"Select episodes",exact:true}).click();
    await expect(list.locator('input[type="checkbox"]')).toHaveCount(46);
    await page.getByRole("button",{name:"Select all visible (46)",exact:true}).click();
    await page.getByRole("button",{name:"Clear selection",exact:true}).click();
    await expect(list.locator('input[type="checkbox"]:checked')).toHaveCount(0);
    await page.getByRole("button",{name:"Done selecting episodes",exact:true}).click();
    expect(errors).toEqual([]);
    const evidence={rows:46,default_checkboxes:0,one_quiet_primary_action_per_row:true,layout,colorChecks,
      explicit_selection_only:true,filter_clears_hidden_selection:true,keyboard_details_and_escape:true,
      channel_confirmation_preserved:true,selection_changes_invalidate_transfer_review:true,
      recovery_calls:calls,narrow_full_titles:true,no_processing_or_upload:true,stored_data_changed:false,errors};
    await fs.writeFile(path.join(output,"evidence.json"),JSON.stringify(evidence,null,2));
    console.log(JSON.stringify(evidence,null,2));
  }
}finally{await browser.close();}
