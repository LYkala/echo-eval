import { CloudEnvironmentCheck } from "@/components/cloud-environment-check";
import { ConsoleClient } from "@/components/console-client";
import { cloudMode } from "@/lib/cloud-mode";

export default function EnvPage() {
  return cloudMode() ? <CloudEnvironmentCheck /> : <ConsoleClient section="env" />;
}
