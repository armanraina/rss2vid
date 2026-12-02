export function pollWhileVisible(read:()=>Promise<void|boolean>,interval:number,initialDelay=0){
  let active=true,running=false,timer:ReturnType<typeof setTimeout>;
  async function poll(){
    if(!active||running||document.hidden)return;
    running=true;
    let again:void|boolean=undefined;
    try{again=await read();}
    finally{
      running=false;
      if(active&&!document.hidden&&again!==false)timer=setTimeout(()=>void poll(),interval);
    }
  }
  function visibility(){
    clearTimeout(timer);
    if(!document.hidden)void poll();
  }
  document.addEventListener("visibilitychange",visibility);
  if(initialDelay){if(!document.hidden)timer=setTimeout(()=>void poll(),initialDelay);}
  else void poll();
  return()=>{active=false;clearTimeout(timer);document.removeEventListener("visibilitychange",visibility);};
}
