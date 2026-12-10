import type { EvaluationLabel } from "@/lib/evaluation-label";

export async function uploadVoice(file: File, label: EvaluationLabel) {
  const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), n=>n.toString(16).padStart(2,"0")).join("");
  const chunk = 4 * 1024 * 1024;
  if (!file.size || file.size > 256*1024*1024) throw Error("语音数据包须小于等于 256 MiB");
  let result;
  for(let offset=0;offset<file.size;offset+=chunk) {
    const q=new URLSearchParams({name:file.name,upload:key,size:String(file.size),offset:String(offset),label});
    const res=await fetch("/api/datasets/voice?"+q,{method:"POST",body:file.slice(offset,offset+chunk)});
    result=await res.json();
    if(!res.ok) throw Error(result.error || "语音包上传失败");
  }
  return result as {id:string;name:string;caseCount:number;roundCount:number};
}
