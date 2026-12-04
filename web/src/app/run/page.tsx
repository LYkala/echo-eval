import { ConsoleClient } from "@/components/console-client";
import { cloudMode } from "@/lib/cloud-mode";

export default function RunPage() {
  return <ConsoleClient section="run" cloud={cloudMode()} />;
}