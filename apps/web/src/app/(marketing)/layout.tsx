import type { ReactElement, ReactNode } from "react";
import { MarketingFooter } from "../../components/marketing/MarketingFooter";
import { MarketingNavbar } from "../../components/marketing/MarketingNavbar";

export default function MarketingLayout({ children }: { children: ReactNode }): ReactElement {
  return (
    <div className="flex min-h-screen flex-col overflow-x-hidden">
      <MarketingNavbar />
      <main className="flex-1">{children}</main>
      <MarketingFooter />
    </div>
  );
}
