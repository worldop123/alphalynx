import { redirect } from "next/navigation";

export default function AdminSettingsRedirectPage(): never {
  redirect("/system");
}
