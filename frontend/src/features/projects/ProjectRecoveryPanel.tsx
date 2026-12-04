import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { ApiError } from "../../api/http";
import { ConfirmActionDialog } from "../../components/ConfirmActionDialog";
import { ErrorBanner } from "../../components/ErrorBanner";
import { confirmProjectRecovery, projectLifecycleMessage, projectRecoveryKey, useProjectRecovery, type ProjectLocation } from "./lifecycle";

function recoveryPurposeLabel(purpose: string): string {
  switch (purpose) {
    case "asset_transfer": return "Asset transfer";
    case "copy_preferences": return "Preference copy";
    case "project_asset_edit": return "Project asset edit";
    default: return "Interrupted change";
  }
}

export function ProjectRecoveryPanel({ project, showEmpty = false }: { project: ProjectLocation; showEmpty?: boolean }) {
  return <RecoveryStatus key={JSON.stringify(projectRecoveryKey(project))} project={project} showEmpty={showEmpty} />;
}

function RecoveryStatus({ project, showEmpty }: { project: ProjectLocation; showEmpty: boolean }) {
  const heading = useId();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const reviewButton = useRef<HTMLButtonElement>(null);
  const client = useQueryClient();
  const recovery = useProjectRecovery(project);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [feedback, setFeedback] = useState<{ message: string; error: boolean } | null>(null);
  const transactions = recovery.isSuccess ? recovery.data.transactions : [];
  const guidance = recovery.isSuccess ? recovery.data.guidance : null;
  const selected = transactions.find(({ transactionId, status }) => transactionId === selectedId && status === "confirmable");

  useEffect(() => {
    if (selectedId !== null || !reviewButton.current) return;
    const button = reviewButton.current;
    reviewButton.current = null;
    (button.isConnected && !button.disabled ? button : headingRef.current)?.focus();
  }, [selectedId]);

  async function confirm() {
    if (!selected || pending) return;
    setPending(true);
    setFeedback(null);
    try {
      await confirmProjectRecovery(client, project.id, selected.transactionId);
      setFeedback({ message: "Recovery confirmed.", error: false });
    } catch (error) {
      const message = projectLifecycleMessage(error, "Recovery could not be confirmed. Check that the checkout is still registered.");
      if (error instanceof ApiError && error.status === 409) {
        setFeedback({ message: `${message} Review the updated recovery status before confirming again.`, error: true });
      } else {
        setFeedback({ message, error: true });
      }
      if (error instanceof ApiError && [401, 403, 404, 409].includes(error.status)) {
        await client.invalidateQueries({ queryKey: projectRecoveryKey(project), exact: true });
      }
    } finally {
      setSelectedId(null);
      setPending(false);
    }
  }

  if (!showEmpty && !transactions.length && !guidance && !recovery.isError && !feedback) return null;
  return (
    <section className="project-row section-stack" aria-labelledby={heading}>
      <h3 id={heading} ref={headingRef} tabIndex={-1}>Project recovery</h3>
      {recovery.isPending ? <p role="status">Checking for interrupted changes…</p> : null}
      {recovery.isError ? <>
        <ErrorBanner message={projectLifecycleMessage(recovery.error, "Recovery status is unavailable. Check that the project is still registered and HAM is up to date.")} />
        <div><button type="button" className="action-pill action-pill--md" onClick={() => void recovery.refetch()}>Check recovery status</button></div>
      </> : null}
      {guidance ? <p role="status">{guidance}</p> : null}
      {showEmpty && recovery.isSuccess && !transactions.length && !guidance && !feedback ? <p>No interrupted changes found.</p> : null}
      {feedback ? feedback.error ? <ErrorBanner message={feedback.message} /> : <p role="status">{feedback.message}</p> : null}
      {transactions.length ? (
        <ul className="project-list">
          {transactions.map((transaction) => (
            <li className="project-row section-stack" key={transaction.transactionId}>
              <strong>{recoveryPurposeLabel(transaction.purpose)}</strong>
              <code className="project-path">{transaction.transactionId}</code>
              <p>{transaction.guidance}</p>
              <RecoveryPaths paths={transaction.relativePaths} />
              {transaction.retainedPath ? (
                <p>Retained directory next to the project registry <code className="project-path">{transaction.retainedPath}</code></p>
              ) : null}
              {transaction.status === "confirmable" ? (
                <div><button type="button" className="action-pill action-pill--md" disabled={pending || recovery.isFetching}
                  aria-label={`Review recovery for ${transaction.transactionId}`}
                  onClick={(event) => {
                    reviewButton.current = event.currentTarget;
                    setFeedback(null);
                    setSelectedId(transaction.transactionId);
                  }}>Review recovery</button></div>
              ) : <p>Manual recovery required.</p>}
            </li>
          ))}
        </ul>
      ) : null}
      <ConfirmActionDialog open={Boolean(selected)} title={`Confirm recovery for ${project.name}?`}
        description={<>Review the interrupted change in <code className="project-path">{project.root}</code> before confirming.</>}
        note={selected ? <>
          <p>Transaction <code className="project-path">{selected.transactionId}</code></p>
          <p>{selected.guidance}</p>
          <RecoveryPaths paths={selected.relativePaths} />
        </> : undefined}
        confirmLabel="Confirm recovery" pendingLabel="Confirming recovery" confirmTone="primary" isPending={pending}
        onConfirm={confirm} onOpenChange={(open) => { if (!open) setSelectedId(null); }} />
    </section>
  );
}

function RecoveryPaths({ paths }: { paths: string[] }) {
  if (!paths.length) return null;
  return (
    <ul aria-label="Affected checkout paths">
      {paths.map((path) => <li key={path}><code className="project-path">{path}</code></li>)}
    </ul>
  );
}
