import type { ReactNode } from "react";

import { BootstrapBanner } from "../features/bootstrap";
import { RouteErrorBoundary } from "./ErrorBoundary";
import { Sidebar } from "./Sidebar";

interface ShellProps {
  children: ReactNode;
  onRefresh: () => void | Promise<void>;
  refreshPending: boolean;
  inProjectArea?: boolean;
}

export function Shell({ children, onRefresh, refreshPending, inProjectArea = false }: ShellProps) {
  return (
    <div className="app-shell">
      <Sidebar onRefresh={onRefresh} refreshPending={refreshPending} inProjectArea={inProjectArea} />
      <main className="app-main ui-scrollbar">
        <div className="page-shell">
          {!inProjectArea ? <BootstrapBanner /> : null}
          <RouteErrorBoundary>{children}</RouteErrorBoundary>
        </div>
      </main>
    </div>
  );
}
