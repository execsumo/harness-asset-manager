import { useId } from "react";

import { ErrorBanner } from "../../components/ErrorBanner";
import { projectLifecycleMessage, useProjectWriteSettings } from "./lifecycle";

const writeCapabilities = [
  { key: "transfers", label: "Project asset transfers", flag: "project-transfers" },
  { key: "userImports", label: "Imports from Project to User", flag: "project-user-imports" },
  { key: "preferenceCopies", label: "Project preference copies", flag: "project-preference-copies" },
] as const;

export function ProjectWriteSettingsPanel() {
  const heading = useId();
  const settings = useProjectWriteSettings();

  return (
    <section className="project-row section-stack" aria-labelledby={heading}>
      <h3 id={heading}>Project write settings</h3>
      {settings.isPending ? <p role="status">Checking write settings…</p> : null}
      {settings.isError ? <>
        <ErrorBanner message={projectLifecycleMessage(settings.error, "Project write settings are unavailable in this version of HAM.")} />
        <div><button type="button" className="action-pill action-pill--md"
          onClick={() => void settings.refetch()}>Check write settings</button></div>
      </> : null}
      {settings.isSuccess ? (
        <dl className="project-facts">
          {writeCapabilities.map(({ key, label, flag }) => {
            const { available, configured, reason } = settings.data[key];
            return (
              <div key={key}>
                <dt><strong>{label}</strong></dt>
                <dd>
                  {reason === "available" && available ? <>Available. To turn off, run <code className="project-path">ham project-writes --disable-{flag}</code> on this machine.</>
                    : reason === "disabled" ? <>Disabled. To turn on, run <code className="project-path">ham project-writes --enable-{flag}</code> on this machine.</>
                    : reason === "restart_required" ? <>Restart required. Restart HAM on this machine to {configured ? "enable" : "disable"} this capability.</>
                    : "Unavailable on this machine."}
                </dd>
              </div>
            );
          })}
        </dl>
      ) : null}
    </section>
  );
}
