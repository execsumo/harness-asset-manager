import * as Dialog from "@radix-ui/react-dialog";
import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";

import { ErrorBanner } from "../../components/ErrorBanner";
import { projectLifecycleMessage, relinkProject } from "./lifecycle";
import type { Project } from "./model";

export function ProjectRelinkDialog({ project, onClose, onRestoreFocus }: {
  project: Project;
  onClose: () => void;
  onRestoreFocus: () => void;
}) {
  const client = useQueryClient();
  const [root, setRoot] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const preventWhilePending = (event: Event) => { if (pending) event.preventDefault(); };

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!root || pending) return;
    setPending(true);
    setError(null);
    try {
      await relinkProject(client, project.id, root);
      onClose();
    } catch (error) {
      setError(projectLifecycleMessage(error, "Could not relink the checkout. Check that the project is still registered."));
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open && !pending) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="dialog-content project-editor" onEscapeKeyDown={preventWhilePending}
          onInteractOutside={preventWhilePending} onCloseAutoFocus={(event) => { event.preventDefault(); onRestoreFocus(); }}>
          <Dialog.Title className="dialog-title">Relink {project.name}</Dialog.Title>
          <Dialog.Description className="dialog-description">
            Enter the new absolute path to the original checkout. For a different clone or worktree, use Add project.
          </Dialog.Description>
          <form className="section-stack" onSubmit={(event) => void submit(event)}>
            <label className="project-editor__field">New checkout path
              <input className="text-input project-path" required maxLength={4096} pattern="/.*" disabled={pending}
                value={root} onChange={(event) => setRoot(event.currentTarget.value)} />
            </label>
            {error ? <ErrorBanner message={error} /> : null}
            <div className="dialog-actions">
              <Dialog.Close asChild><button type="button" className="btn btn-secondary" disabled={pending}>Cancel</button></Dialog.Close>
              <button type="submit" className="btn btn-primary" disabled={pending || !root} aria-busy={pending}>
                {pending ? "Relinking…" : "Relink checkout"}
              </button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
