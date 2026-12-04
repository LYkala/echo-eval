import { ConsoleClient } from "@/components/console-client";
import { cloudMode } from "@/lib/cloud-mode";

export default function EnvPage() {
  return <ConsoleClient section="env" cloud={cloudMode()} />;
}
