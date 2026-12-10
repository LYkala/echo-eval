import { readAgentTaskImage } from "@/lib/agent-tasks";
import { readCloudAgentTaskImage } from "@/lib/cloud-agent-task";
import { cloudMode } from "@/lib/cloud-mode";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(_request: Request, { params }: { params: Promise<{ id: string; image: string }> }) {
  const { id, image } = await params;
  const png = await (cloudMode() ? readCloudAgentTaskImage(id, image) : readAgentTaskImage(id, image));
  if (!png) return new Response(null, { status: 404 });
  return new Response(new Uint8Array(png), {
    headers: {
      "Content-Type": "image/png",
      "Content-Length": String(png.length),
      "Cache-Control": "private, max-age=86400, immutable",
      "X-Content-Type-Options": "nosniff",
    },
  });
}
