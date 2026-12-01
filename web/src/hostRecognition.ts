export type HostState={person_id:string;name:string;status:string;reason:string;usable_reference_count:number;
  auto_capture_suppressed?:boolean;candidate_count?:number;candidates?:unknown[];learning_available?:boolean;
  initialization?:{status?:string;reason?:string;tried?:number};
  references?:{id:string;title:string;seconds:number;usable:boolean;reason:string}[]};
export type HostSetup={feed:string;revision:number;enabled:boolean;auto_reuse_hosts_enabled:boolean;
  host_fingerprint_consent:boolean;recognition_enabled?:boolean;setup_complete:boolean;hosts:HostState[]};
export const recognitionOn=(setup:HostSetup)=>setup.recognition_enabled??
  !!(setup.enabled&&setup.auto_reuse_hosts_enabled&&setup.host_fingerprint_consent);
export const canLearn=(host:HostState)=>!host.auto_capture_suppressed&&(host.learning_available??
  (!["waiting","error","running"].includes(host.initialization?.status||"")&&
    (host.candidate_count??host.candidates?.length??0)>0));
export function hostStatus(host:HostState,setup:HostSetup){
  if(!recognitionOn(setup))return "Automatic recognition is off";
  if(host.auto_capture_suppressed)return "Voice learning paused";
  if(host.status==="ready")return "Voice ready";
  if(host.status==="initializing"||host.initialization?.status==="running")return "Preparing voice…";
  if(host.initialization?.status==="error")return "Voice recognition needs attention";
  if(!canLearn(host))
    return "Waiting for confirmed speech";
  return "Ready to learn from confirmed speech";
}
