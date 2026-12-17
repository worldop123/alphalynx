import { redirect } from "next/navigation";

export default function TenantAdminRedirectPage(): never {
  redirect("/tenant-admin");
}
