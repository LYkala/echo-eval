import { dialogueCatalog } from "@/lib/dialogue-sequence";

export const dynamic = "force-dynamic";

export async function GET() {
  try {
    return Response.json({ items: await dialogueCatalog() });
  } catch {
    return Response.json({ error: "无法读取主对话语种，请刷新后重试" }, { status: 503 });
  }
}
