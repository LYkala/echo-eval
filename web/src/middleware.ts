import { NextResponse, type NextRequest } from "next/server";
import { rejectCloudAdmin } from "@/lib/cloud-admin";

export async function middleware(request: NextRequest) {
  if (process.env.ECHO_EVAL_MODE !== "cloud") return NextResponse.next();
  if (request.nextUrl.pathname === "/api/agent" || request.nextUrl.pathname.startsWith("/api/agent/")) {
    return NextResponse.next();
  }
  const rejected = await rejectCloudAdmin(request, request.nextUrl.origin);
  if (rejected) return rejected;
  const response = NextResponse.next();
  response.headers.set("Cache-Control", "private, no-store");
  return response;
}

export const config = { matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"] };
