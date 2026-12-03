import { NextResponse, type NextRequest } from "next/server";
import { rejectCloudAdmin } from "@/lib/cloud-admin";

export async function middleware(request: NextRequest) {
  if (process.env.ECHO_EVAL_MODE !== "cloud") return NextResponse.next();
  const rejected = await rejectCloudAdmin(request, request.nextUrl.origin);
  if (rejected) return rejected;
  const response = NextResponse.next();
  response.headers.set("Cache-Control", "private, no-store");
  return response;
}

// Agent handlers authenticate with Bearer tokens and stream request bodies directly.
export const config = { matcher: ["/((?!api/agent(?:/|$)|_next/static|_next/image|favicon.ico).*)"] };
