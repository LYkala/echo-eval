import { SystemSettings } from "@/components/system-settings";
import { cloudMode } from "@/lib/cloud-mode";

export default function SystemConfigPage() {
  return <SystemSettings cloud={cloudMode()} />;
}
