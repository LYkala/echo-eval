import { existsSync } from "node:fs";
import path from "node:path";
import { NextResponse } from "next/server";
import { readRunParamDefaults } from "@/lib/run-params";
import { webDataRoot } from "@/lib/paths";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** Current device defaults for the run and calibration forms. */
export async function GET() {
  try {
    const defaults = readRunParamDefaults();
    const source = existsSync(path.join(webDataRoot(), "device-config.json"))
      ? "系统配置"
      : "configs/device.yaml";
    return NextResponse.json({ defaults, source });
  } catch (e) {
    return NextResponse.json({ error: String(e) }, { status: 500 });
  }
}
