import Link from "next/link";
import { ConsoleClient } from "@/components/console-client";
import { cloudMode } from "@/lib/cloud-mode";

export default function CalibratePage() {
  if (cloudMode()) return (
    <section className="mx-auto max-w-3xl space-y-4">
      <h1 className="text-xl font-semibold">预置校准</h1>
      <p className="text-sm text-muted-foreground">在 S50 所在现场下载本次评测集，执行校准后再启动测试。现场执行端会使用本机的预置缓存。</p>
      <pre className="overflow-auto rounded-md border bg-card p-4 text-sm"><code>python -m echo_eval precondition-calibrate --config configs/device.yaml --excel dataset.xlsx --backend vl</code></pre>
      <p className="text-sm text-muted-foreground">使用模型校准时，先在现场为该命令准备模型配置。</p>
      <Link href="/datasets" className="text-sm text-primary underline">打开数据集</Link>
    </section>
  );
  return <ConsoleClient section="calibrate" />;
}
