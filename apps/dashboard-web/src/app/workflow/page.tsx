import { redirect } from "next/navigation";

// Old URL kept as a redirect so existing bookmarks still resolve.
export default function LegacyWorkflowRedirect() {
  redirect("/dev/workflow");
}
