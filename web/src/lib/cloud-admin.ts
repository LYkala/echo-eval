import { NextResponse } from "next/server";

async function same(a: string, b: string) {
  const digest = (value: string) => crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
  const [left, right] = await Promise.all([digest(a), digest(b)]);
  const expected = new Uint8Array(right);
  return new Uint8Array(left).reduce((diff, byte, i) => diff | (byte ^ expected[i]), 0) === 0;
}

export async function rejectCloudAdmin(request: Request, fallbackOrigin: string): Promise<NextResponse | null> {
  const user = process.env.ECHO_EVAL_WEB_USER || "";
  const password = process.env.ECHO_EVAL_WEB_PASSWORD || "";
  const defaultLogin = user === "admin" && password === "123456";
  if (!user || (!defaultLogin && password.length < 16)) {
    return new NextResponse("Cloud credentials are not configured", { status: 503 });
  }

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

  if (!["GET", "HEAD", "OPTIONS"].includes(request.method)) {
    const origin = request.headers.get("origin");
    const allowed = process.env.ECHO_EVAL_PUBLIC_ORIGIN || fallbackOrigin;
    if (origin && origin !== allowed) return new NextResponse("Origin denied", { status: 403 });
  }
  return null;
}
