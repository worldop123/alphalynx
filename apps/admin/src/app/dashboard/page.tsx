import { redirect } from "next/navigation";

export default function AdminDashboardRedirect(): never {
  redirect("/");
}
