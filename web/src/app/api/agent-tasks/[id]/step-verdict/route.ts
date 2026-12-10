import { NextResponse } from "next/server";
import { setAgentStepVerdict } from "@/lib/agent-tasks";
import { setCloudAgentStepVerdict } from "@/lib/cloud-agent-task";
import { cloudMode } from "@/lib/cloud-mode";

export const runtime = "nodejs";

export async function PUT(request: Request, context: { params: Promise<{ id: string }> }) {
  const { id } = await context.params;
  const body = await request.json().catch(() => null) as { step?: unknown; verdict?: unknown } | null;
  const step = body?.step;
  const verdict = body?.verdict;
  if (typeof step !== "number" || !Number.isSafeInteger(step) || step < 1 ||
      (verdict !== "passed" && verdict !== "failed" && verdict !== null)) {
    return NextResponse.json({ error: "请选择一条语料及人工标记结果" }, { status: 400 });
  }
  try {
    const setVerdict = cloudMode() ? setCloudAgentStepVerdict : setAgentStepVerdict;
    const result = setVerdict(id, step, verdict);
    if (result === "missing") return NextResponse.json({ error: "任务或语料不存在" }, { status: 404 });
    if (result === "pending") return NextResponse.json({ error: "请等待该语料执行完毕" }, { status: 409 });
    return NextResponse.json({ verdict });
  } catch (error) {
    console.error("保存探索式评测人工标记失败", id, step, error);
    return NextResponse.json({ error: "保存人工标记失败，请重试" }, { status: 500 });
  }
}
