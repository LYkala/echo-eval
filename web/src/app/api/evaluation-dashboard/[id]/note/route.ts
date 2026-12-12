import { NextResponse } from "next/server";
import { DASHBOARD_NOTE_MAX_LENGTH } from "@/lib/evaluation-dashboard-types";
import { setJobDashboardNote } from "@/lib/jobs";

export const runtime = "nodejs";

export async function PUT(request: Request, { params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const body = await request.json().catch(() => null) as { note?: unknown } | null;
  if (typeof body?.note !== "string" || body.note.trim().length > DASHBOARD_NOTE_MAX_LENGTH) {
    return NextResponse.json({ error: `备注最多 ${DASHBOARD_NOTE_MAX_LENGTH} 字。` }, { status: 400 });
  }
  const note = body.note.trim();
  try {
    if (!setJobDashboardNote(id, note)) {
      return NextResponse.json({ error: "找不到该评测任务。" }, { status: 404 });
    }
    return NextResponse.json({ note });
  } catch (error) {
    console.error("无法保存评测任务备注", error);
    return NextResponse.json({ error: "备注保存失败，请重试。" }, { status: 500 });
  }
}
