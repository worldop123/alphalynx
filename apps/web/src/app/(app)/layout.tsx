import type { ReactElement, ReactNode } from "react";
import { AppShell } from "../../components/AppShell";
import { ConsoleRealtimeProvider } from "../../lib/realtime/consoleContext";

export default function ConsoleLayout({ children }: { children: ReactNode }): ReactElement {
  return (
    <ConsoleRealtimeProvider>
      <AppShell>{children}</AppShell>
    </ConsoleRealtimeProvider>
  );
}
