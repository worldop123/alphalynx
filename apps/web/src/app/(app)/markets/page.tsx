import { redirect } from "next/navigation";

export default function MarketsIndexRedirectPage(): never {
  redirect("/markets/BTC-USDT-USDT");
}
