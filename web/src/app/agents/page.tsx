import { notFound } from "next/navigation";
import { CloudAgentDevices } from "@/components/cloud-agent-devices";
import { cloudMode } from "@/lib/cloud-mode";

export default function AgentDevicesPage() {
  if (!cloudMode()) notFound();
  return <CloudAgentDevices />;
}
