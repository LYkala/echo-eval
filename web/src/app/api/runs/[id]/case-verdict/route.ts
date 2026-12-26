import { NextResponse } from "next/server";
import { setJobCaseVerdict } from "@/lib/jobs";

export const runtime = "nodejs";

export async function PUT(req: Request, ctx: { params: Promise<{ id: string }> }) {
  const { id } = await ctx.params;
  const body = await req.json().catch(() => null);
  const verdict = body?.verdict;
  const index = body?.utteranceIndex;
  if (typeof body?.caseId !== "string" || !body.caseId.trim() ||
      (verdict !== "passed" && verdict !== "failed" && verdict !== null)) {
    return NextResponse.json({ error: "请提供用例并选择通过、失败或恢复自动判定" }, { status: 400 });
  }
  if (index !== undefined && (!Number.isSafeInteger(index) || index < 1 ||
      typeof body.captureKey !== "string" || !/^[0-9a-f]{64}$/.test(body.captureKey))) {
    return NextResponse.json({ error: "语料序号或执行记录无效" }, { status: 400 });
  }
  try {
    if (!setJobCaseVerdict(id, body.caseId, verdict, index === undefined ? undefined : { index, captureKey: body.captureKey })) {
      return NextResponse.json({ error: index === undefined ? "任务或用例不存在" : "任务、用例或语料不存在" }, { status: 404 });
    }
    return NextResponse.json({ verdict });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "保存手工标记失败" }, { status: 409 });
  }
}
