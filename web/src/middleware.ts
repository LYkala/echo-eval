import { NextResponse, type NextRequest } from "next/server";

async function same(a: string, b: string) {
  const digest = (value: string) => crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  const [left, right] = await Promise.all([digest(a), digest(b)]);
  return new Uint8Array(left).reduce((diff, byte, i) => diff | (byte ^ new Uint8Array(right)[i]), 0) === 0;
}

export async function middleware(request: NextRequest) {
  if (process.env.ECHO_EVAL_MODE !== "cloud") return NextResponse.next();
  if (request.nextUrl.pathname === "/api/agent" || request.nextUrl.pathname.startsWith("/api/agent/")) {
    return NextResponse.next();
  }
  const user = process.env.ECHO_EVAL_WEB_USER || "";
  const password = process.env.ECHO_EVAL_WEB_PASSWORD || "";
  if (!user || password.length < 16) return new NextResponse("Cloud credentials are not configured", { status: 503 });
  const header = request.headers.get("authorization") || "";
  let credentials = "";
  try {
    if (header.startsWith("Basic ")) credentials = atob(header.slice(6));
  } catch { /* Reject malformed credentials. */ }
  if (!(await same(credentials, `${user}:${password}`))) {
    return new NextResponse("Authentication required", {
      status: 401, headers: { "WWW-Authenticate": 'Basic realm="Echo Eval"', "Cache-Control": "no-store" },
    });
  }
  if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method)) {
    const origin = request.headers.get("origin");
    const allowed = process.env.ECHO_EVAL_PUBLIC_ORIGIN || request.nextUrl.origin;
    if (origin && origin !== allowed) return new NextResponse("Origin denied", { status: 403 });
  }
  const response = NextResponse.next();
  response.headers.set("Cache-Control", "private, no-store");
  return response;
}

export const config = { matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"] };
