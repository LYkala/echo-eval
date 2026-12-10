import { NextResponse } from "next/server";
import { listBuiltinDatasets, listDatasets, saveUpload } from "@/lib/datasets";
import { isEvaluationLabel } from "@/lib/evaluation-label";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  const builtins = listBuiltinDatasets();
  const items = listDatasets();
  return NextResponse.json({ items: [...builtins, ...items] });
}

export async function POST(req: Request) {
  const form = await req.formData();
  const file = form.get("file");
  if (!(file instanceof File)) {
    return NextResponse.json({ error: "缺少 file" }, { status: 400 });
  }
  const labels = form.getAll("label");
  const label = labels[0] ?? "sec-control";
  if (labels.length > 1 || !isEvaluationLabel(label)) {
    return NextResponse.json({ error: "无效的评测集标签" }, { status: 400 });
  }
  try {
    const meta = await saveUpload(file, label);
    return NextResponse.json(meta);
  } catch (e) {
    return NextResponse.json({ error: String(e) }, { status: 400 });
  }
}
