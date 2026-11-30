// Render the real panel in isolation; all Studio requests are intercepted and external requests denied.
import {createServer} from "node:http";
import {fileURLToPath} from "node:url";
import {chromium,expect} from "@playwright/test";
import {build} from "vite";

const root=fileURLToPath(new URL(".",import.meta.url));
const entry="virtual:youtube-panel-smoke";
const bundle=await build({root,configFile:false,logLevel:"error",plugins:[{
  name:"test-entry",resolveId(id){if(id===entry)return "\0"+id;},
  load(id){if(id==="\0"+entry)return `
    import React from 'react'; import {createRoot} from 'react-dom/client';
    import Panel from '/src/YouTubePanel.tsx';
    createRoot(document.querySelector('main')).render(React.createElement(Panel,
      {artifact:{id:'fixture',decision:'approved',stale:false,sample:false,snapshot:{title:'Test episode'}},
       beforeUpload:async()=>{window.flushed=true}}));`;}
}],build:{write:false,rollupOptions:{input:entry},minify:false}});
const script=bundle.output.find(x=>x.type==="chunk").code;
const server=createServer((req,res)=>{
  if(req.url==="/app.js") {res.writeHead(200,{"Content-Type":"text/javascript"});res.end(script);}
  else {res.writeHead(200,{"Content-Type":"text/html"});res.end('<main></main><script type="module" src="/app.js"></script>');}
});
await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
let browser;
try {
  const origin=`http://127.0.0.1:${server.address().port}`;
  browser=await chromium.launch({executablePath:process.argv[2]||undefined,chromiumSandbox:true});
  const page=await browser.newPage();
  let channel=null,transfer=null;
  const writes=[],errors=[];
  page.on("pageerror",error=>errors.push(String(error)));
  await page.route("**/*",route=>{
    const url=new URL(route.request().url()), body=route.request().postDataJSON();
    if(url.origin!==origin)return route.abort();
    if(!url.pathname.startsWith("/api/"))return route.continue();
    let response;
    if(url.pathname==="/api/youtube/status")response={configured:true,message:"",channel};
    else if(url.pathname==="/api/youtube/connect"){
      writes.push(url.pathname);expect(body.terms_accepted).toBe(true);
      channel={id:"test-channel",title:"Test channel"};response={channel};
    }else if(url.pathname==="/api/youtube/artifacts/fixture/upload"){
      writes.push(url.pathname);expect(body).toEqual({channel_id:channel.id,title:"Reviewed title",
        description:"Final description",visibility:"private",made_for_kids:false});
      transfer={id:"intent",status:"uploaded",sent:12,total:12,video_id:"fixture",task:null,metadata:body};
      response=transfer;
    }else if(url.pathname==="/api/youtube/artifacts/fixture")response={transfer};
    else throw new Error("Unplanned request: "+url.pathname);
    return route.fulfill({json:response});
  });
  await page.goto(origin);
  await page.getByText("Upload to YouTube",{exact:true}).click();
  await expect(page.getByRole("button",{name:"Connect YouTube"})).toBeDisabled();
  await page.getByRole("checkbox").check();
  await page.getByRole("button",{name:"Connect YouTube"}).click();
  await expect(page.getByLabel("Visibility")).toHaveValue("private");
  expect(await page.getByLabel("Visibility").locator("option").allTextContents()).toEqual(["Private","Unlisted","Public"]);
  await page.getByLabel("Video title").fill("Reviewed title");
  await page.getByLabel("Description",{exact:true}).fill("Final description");
  await page.getByLabel("Is this video made for kids?").selectOption("no");
  await page.getByRole("button",{name:"Confirm upload · private"}).click();
  await expect(page.getByRole("link",{name:/Review processing/})).toBeVisible();
  expect(await page.evaluate(()=>window.flushed)).toBe(true);
  expect(writes).toEqual(["/api/youtube/connect","/api/youtube/artifacts/fixture/upload"]);
  expect(errors).toEqual([]);
  console.log("Standalone panel: consent, channel, visibility options, private default, metadata and receipt passed.");
} finally {
  await browser?.close();
  await new Promise(resolve=>server.close(resolve));
}
