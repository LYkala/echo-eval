import { NextResponse } from "next/server";
import { rejectCloudAdmin } from "@/lib/cloud-admin";
import { cloudMode } from "@/lib/cloud-mode";
import { addPair, versions } from "@/lib/s50-releases";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
const error = (message: string,status=400) => NextResponse.json({error:message},{status});
const auth = (req: Request) => cloudMode() ? rejectCloudAdmin(req,new URL(req.url).origin) : error("仅限云端控制台",404);
const cache = {"Cache-Control":"private, no-store"};
let uploading = false;

export async function GET(req: Request) {
  const denied = await auth(req);
  if (denied) return denied;
  if (new URL(req.url).searchParams.has("download")) return error("此接口仅提供 APK 版本列表", 404);
  try {
    return NextResponse.json({items:versions()},{headers:cache});
  } catch { return error("未能读取 APK 版本库",503); }
}

export async function POST(req: Request) {
  const denied = await auth(req);
  if (denied) return denied;
  const site = new URL(req.url).searchParams.get("site");
  const length = Number(req.headers.get("content-length"));
  if (site !== "CN-B" && site !== "EG") return error("站点无效");
  if (!req.headers.get("content-type")?.startsWith("multipart/form-data;") ||
      !Number.isSafeInteger(length) || length<1 || length>129*1024*1024 ||
      req.headers.has("transfer-encoding")) return error("请上传两份 APK，每份不超过 64 MiB",413);
  if (uploading) return error("另一组 APK 正在校验，请稍后重试",409);
  uploading = true;
  try {
    const form = await req.formData();
    const app = form.get("app"), test = form.get("test");
    if (!(app instanceof File) || !(test instanceof File) || Array.from(form).length!==2)
      return error("需要一组主包和测试包");
    const item = await addPair(site,[app,test]);
    return NextResponse.json({item},{status:201,headers:cache});
  } catch {
    return error("校验失败，请核对站点、主包、配套 androidTest 包、签名及测试入口。未执行安装。");
  } finally { uploading = false; }
}
