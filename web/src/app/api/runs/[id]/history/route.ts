import { NextResponse } from "next/server";
import { deleteJobHistory, JobHistoryError } from "@/lib/job-history";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function DELETE(_: Request, ctx: { params: Promise<{ id: string }> }) {
  const { id } = await ctx.params;
  try {
    return NextResponse.json(deleteJobHistory(id));
  } catch (error) {
    if (error instanceof JobHistoryError) {
      return NextResponse.json({ error: error.message }, { status: error.status });
    }
    console.error("删除历史任务失败", id, error);
    return NextResponse.json({ error: "无法删除任务，请检查文件占用后重试" }, { status: 500 });
  }
}
