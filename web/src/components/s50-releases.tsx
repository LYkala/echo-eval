"use client";

import { type FormEvent, useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";

type Library = {
  agent?: {name:string;sha256:string;size:number};
  items: {site:string;id:string;app:{label:string;version:string;signer:string};reason:string}[];
};

export function S50Releases() {
  const [library,setLibrary] = useState<Library>();
  const [busy,setBusy] = useState(false);
  const [message,setMessage] = useState("");
  const load = useCallback(async () => {
    try {
      const reply = await fetch("/api/s50-releases",{cache:"no-store"});
      if(!reply.ok) throw Error();
      setLibrary(await reply.json());
    } catch { setMessage("读取版本库失败，请刷新重试。"); }
  },[]);
  useEffect(()=>{void load();},[load]);
  async function upload(e:FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form=e.currentTarget;
    const body = new FormData(form);
    const site = String(body.get("site"));
    body.delete("site");
    setBusy(true); setMessage("正在核对两份签名、包名和测试入口…");
    try {
      const res=await fetch("/api/s50-releases?site="+site,{method:"POST",body});
      const data=await res.json();
      if (!res.ok) throw Error(data.error || "上传未完成");
      setMessage(data.item.reason || "已入库，可在主对话开测页选择。没有操作设备。");
      form.reset();
      await load();
    } catch(err) {setMessage(err instanceof Error ? err.message : "上传失败");}
    finally {setBusy(false);}
  }
  return <section className="space-y-3 rounded-lg border bg-card p-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="font-semibold">S50 三语环境</h2>
      {library?.agent && <a className="text-sm font-medium text-primary underline" href="/api/s50-releases?download=agent">
        下载 Windows Agent · {library.agent.name}（{Math.ceil(library.agent.size/1048576)} MB）</a>}
    </div>
    <p className="text-xs text-muted-foreground">等待原任务和上传结束，退出旧 Agent。解压新版到独立目录，先运行 CHECK.cmd，再运行 START.cmd。原有任务默认不换包。</p>
    {library?.agent && <p className="break-all font-mono text-xs text-muted-foreground">SHA-256　{library.agent.sha256}</p>}
    <details>
      <summary className="cursor-pointer text-sm font-medium">APK 版本库与上传（{library?.items?.length??0}）</summary>
      <p className="my-3 text-xs text-muted-foreground">内置中国和埃及两组版本。新增版本仅入库，按内容锁定。主包、测试包分别与内置版本同签、等版且入口一致才可选。异签或回装风险版本保留待核验，不会卸载设备上的应用。</p>
      <form className="grid items-end gap-3 text-sm md:grid-cols-[auto_1fr_1fr_auto]" onSubmit={upload}>
        <label>站点<select className="block rounded border p-2" name="site" disabled={busy}><option value="CN-B">中国</option><option value="EG">埃及</option></select></label>
        <label className="min-w-0">助手主包<input required type="file" className="block w-full py-2" accept=".apk" name="app" disabled={busy}/></label>
        <label className="min-w-0">配套 androidTest<input required type="file" className="block w-full py-2" accept=".apk" name="test" disabled={busy}/></label>
        <Button disabled={busy} type="submit">{busy?"校验中":"上传并校验"}</Button>
      </form>
      <p role="status" className="py-2 text-sm">{message}</p>
      {library?.items.map(v=><div className="grid gap-2 border-t py-2 text-xs md:grid-cols-[1fr_auto_auto]" key={v.id}>
        <span className="break-all">{v.site==="EG"?"埃及":"中国"} · {v.app.label} · V{v.app.version}</span>
        <code title={v.id}>{v.id.slice(0,10)}</code>
        <span className={v.reason?"text-amber-800":"text-emerald-700"}>{v.reason || "可选"}</span>
      </div>)}
    </details>
    {!library && message && <p className="text-xs text-muted-foreground">{message}</p>}
  </section>;
}
