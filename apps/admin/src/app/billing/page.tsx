import { redirect } from "next/navigation";

export default function AdminBillingRedirectPage(): never {
  redirect("/finance");
}
