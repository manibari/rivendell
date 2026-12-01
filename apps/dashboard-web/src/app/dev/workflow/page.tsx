import { redirect } from "next/navigation";

// Default landing: the UI Feature flow. Users navigate to /backend, /slide,
// /maintenance via the inline tab nav rendered by the [flow] sub-route.
export default function WorkflowIndex() {
  redirect("/dev/workflow/ui");
}
