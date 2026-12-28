import { notFound } from "next/navigation";
import { ModuleTestsClient } from "@/components/module-tests-client";
import { cloudMode } from "@/lib/cloud-mode";

export const dynamic = "force-dynamic";

export default function ModuleTestsPage() {
  if (!cloudMode()) notFound();
  return <ModuleTestsClient />;
}
