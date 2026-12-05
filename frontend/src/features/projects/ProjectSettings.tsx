import * as Dialog from "@radix-ui/react-dialog";
import { useEffect, useRef, useState, type FormEvent, type MouseEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { errorMessage } from "../../api/http";
import { ConfirmActionDialog } from "../../components/ConfirmActionDialog";
import { ErrorBanner } from "../../components/ErrorBanner";
import { PageHeader } from "../../components/PageHeader";
import RouteLoadingPanel from "../../components/RouteLoadingPanel";
import { StatusBadge } from "../../components/ui/StatusBadge";
import { isProjectRemote, PROJECT_REMOTE_MESSAGE, useChangeProjectRegistry, useProjectRegistry } from "./api";
import { canRelinkProject } from "./lifecycle";
import {
  projectHarnessLabels, projectRootLabels, projectWorkspacePath,
  type Project, type ProjectCreate, type ProjectHarness,
} from "./model";
import { ProjectRecoveryPanel } from "./ProjectRecoveryPanel";
import { ProjectRelinkDialog } from "./ProjectRelinkDialog";
import { ProjectWriteSettingsPanel } from "./ProjectWriteSettingsPanel";

type SaveProject = (values: ProjectCreate) => void;

export default function ProjectSettings() {
  const [search, setSearch] = useSearchParams();
  const navigate = useNavigate();
  const [editingId, setEditingId] = useState<string | null>(null);
  const [relinkingId, setRelinkingId] = useState<string | null>(null);
  const [removingId, setRemovingId] = useState<string | null>(null);
  const returnFocus = useRef<HTMLButtonElement>(null);
  const returnFocusFallback = useRef<string | null>(null);
  const navigating = useRef(false);
  const unregisterButton = useRef<HTMLButtonElement>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  const registry = useProjectRegistry();
  const change = useChangeProjectRegistry();
  const adding = search.get("add") === "1";
  const managingId = search.get("project");
  const projects = registry.isSuccess ? registry.data.projects : undefined;
  const editing = projects?.find((project) => project.id === editingId);
  const removing = projects?.find((project) => project.id === removingId);
  const relinking = projects?.find((project) => project.id === relinkingId);
  const mutationError = change.isError ? errorMessage(change.error, "Could not change the project registry.") : null;

  useEffect(() => {
    if (removingId !== null || !unregisterButton.current) return;
    const trigger = unregisterButton.current;
    unregisterButton.current = null;
    (trigger.isConnected ? trigger : addButton.current)?.focus();
  }, [removingId]);

  function setAdding(open: boolean) {
    setSearch((previous) => {
      const next = new URLSearchParams(previous);
      if (open) next.set("add", "1");
      else next.delete("add");
      return next;
    }, { replace: true });
  }

  function setManaging(projectId: string | null) {
    setSearch((previous) => {
      const next = new URLSearchParams(previous);
      if (projectId) next.set("project", projectId);
      else next.delete("project");
      return next;
    }, { replace: true });
  }

  function openFrom(event: MouseEvent<HTMLButtonElement>, open: () => void, fallbackId?: string) {
    returnFocus.current = event.currentTarget;
    returnFocusFallback.current = fallbackId ?? null;
    change.reset();
    open();
  }

  function closeEditor() {
    if (adding) setAdding(false);
    setEditingId(null);
    change.reset();
  }

  const saveProject: SaveProject = ({ name, root, enabledHarnesses }) => {
    if (adding) {
      change.mutate({ kind: "register", record: { name, root, enabledHarnesses } }, {
        onSuccess: (project) => {
          if (project && !projects?.some(({ id }) => id === project.id)) {
            navigating.current = true;
            navigate(projectWorkspacePath(project.id, "skills"), { replace: true });
          } else closeEditor();
        },
      });
    } else if (editing) {
      change.mutate({ kind: "update", projectId: editing.id, changes: { name, enabledHarnesses } }, { onSuccess: closeEditor });
    }
  };

  const restoreFocus = () => {
    const target = returnFocus.current;
    const fallback = returnFocusFallback.current && document.getElementById(returnFocusFallback.current);
    if (!navigating.current) (target?.isConnected ? target : fallback || addButton.current)?.focus();
    returnFocus.current = null;
    returnFocusFallback.current = null;
  };

  return (
    <>
      <div className="page-chrome section-stack">
        <Link className="project-text-link" to="/settings">Settings</Link>
        <PageHeader title="Projects" subtitle="Register local Git checkouts and choose their harnesses."
          actions={projects ? (
            <button ref={addButton} type="button" className="action-pill action-pill--md action-pill--accent"
              onClick={(event) => openFrom(event, () => setAdding(true))}>Add project</button>
          ) : null} />
      </div>
      {registry.isPending ? <RouteLoadingPanel label="Loading projects…" /> : null}
      {registry.isError ? isProjectRemote(registry.error) ? <p role="status">{PROJECT_REMOTE_MESSAGE}</p> : (
        <div className="section-stack">
          <ErrorBanner message={errorMessage(registry.error, "Could not load projects.")} />
          <div><button type="button" className="action-pill action-pill--md" onClick={() => void registry.refetch()}>Try again</button></div>
        </div>
      ) : null}
      {projects?.length === 0 ? (
        <div className="empty-panel" role="status"><h3 className="empty-panel__title">No registered projects</h3></div>
      ) : null}
      {projects && managingId && !projects.some(({ id }) => id === managingId) ? <p role="status">Project not found.</p> : null}
      {projects?.length ? (
        <ul className="project-list">
          {projects.map((project) => {
            const managing = managingId === project.id;
            const manageButtonId = `manage-project-${project.id}`;
            const detailId = `project-detail-${project.id}`;
            return (
              <li className="project-row section-stack" key={project.id}>
                <div className="project-row__line">
                  <div className="project-row__summary">
                    <Link className="project-text-link" to={projectWorkspacePath(project.id, "skills")}><strong>{project.name}</strong></Link>
                    <code className="project-path muted-text">{project.root}</code>
                    <span className="muted-text">{project.enabledHarnesses.map((harness) => projectHarnessLabels[harness]).join(", ") || "No harnesses enabled"}</span>
                  </div>
                  <div className="project-links">
                    {project.rootStatus !== "available" ? <StatusBadge label={projectRootLabels[project.rootStatus]} tone="warning" /> : null}
                    <button id={manageButtonId} type="button" className="action-pill action-pill--md" aria-label={`Manage ${project.name}`}
                      aria-expanded={managing} aria-controls={managing ? detailId : undefined}
                      onClick={() => setManaging(managing ? null : project.id)}>Manage</button>
                    {canRelinkProject(project) ? (
                      <button type="button" className="action-pill action-pill--md" aria-label={`Relink ${project.name}`}
                        onClick={(event) => openFrom(event, () => setRelinkingId(project.id), manageButtonId)}>Relink</button>
                    ) : null}
                    <button type="button" className="action-pill action-pill--md" aria-label={`Edit ${project.name}`}
                      onClick={(event) => openFrom(event, () => setEditingId(project.id))}>Edit</button>
                    <button type="button" className="action-pill action-pill--md action-pill--danger" aria-label={`Unregister ${project.name}`}
                      onClick={(event) => {
                        unregisterButton.current = event.currentTarget;
                        change.reset();
                        setRemovingId(project.id);
                      }}>Unregister</button>
                  </div>
                </div>
                {managing ? <div id={detailId}><ProjectRecoveryPanel project={project} showEmpty /></div> : null}
              </li>
            );
          })}
        </ul>
      ) : null}
      {projects ? <ProjectWriteSettingsPanel /> : null}
      {registry.isSuccess && (adding || editing) ? (
        <ProjectEditor key={adding ? "new" : editing?.id} project={adding ? undefined : editing}
          harnesses={[...new Set(registry.data.targets.map(({ harness }) => harness))]}
          pending={change.isPending} error={mutationError} onClose={closeEditor} onRestoreFocus={restoreFocus}
          onSave={saveProject} />
      ) : null}
      {relinking ? <ProjectRelinkDialog key={relinking.id} project={relinking}
        onClose={() => setRelinkingId(null)} onRestoreFocus={restoreFocus} /> : null}
      <ConfirmActionDialog open={Boolean(removing)} title={`Unregister ${removing?.name ?? "project"}?`}
        description="This removes the local registration. The checkout and User assets stay on disk."
        confirmLabel="Unregister" pendingLabel="Unregistering project" isPending={change.isPending}
        note={mutationError ? <ErrorBanner message={mutationError} /> : undefined}
        onOpenChange={(open) => {
          if (!open) {
            setRemovingId(null);
            change.reset();
          }
        }}
        onConfirm={() => {
          if (!removing) return;
          change.mutate({ kind: "unregister", projectId: removing.id }, {
            onSuccess: () => {
              if (managingId === removing.id) setManaging(null);
              setRemovingId(null);
              change.reset();
            },
          });
        }} />
    </>
  );
}

function ProjectEditor({ project, harnesses, pending, error, onClose, onSave, onRestoreFocus }: {
  project?: Project;
  harnesses: ProjectHarness[];
  pending: boolean;
  error: string | null;
  onClose: () => void;
  onSave: SaveProject;
  onRestoreFocus: () => void;
}) {
  const [name, setName] = useState(project?.name ?? "");
  const [root, setRoot] = useState(project?.root ?? "");
  const [enabledHarnesses, setEnabledHarnesses] = useState(project?.enabledHarnesses ?? []);
  const label = project ? "Save project" : "Register project";
  const preventWhilePending = (event: Event) => { if (pending) event.preventDefault(); };

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!pending && name.trim()) onSave({ name: name.trim(), root, enabledHarnesses });
  }

  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open && !pending) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="dialog-content project-editor" onEscapeKeyDown={preventWhilePending}
          onInteractOutside={preventWhilePending} onCloseAutoFocus={(event) => { event.preventDefault(); onRestoreFocus(); }}>
          <Dialog.Title className="dialog-title">{project ? "Edit project" : "Add project"}</Dialog.Title>
          <Dialog.Description className="dialog-description">
            {project ? "Change the display name and enabled harnesses." : "Enter the absolute path to an existing Git checkout."}
          </Dialog.Description>
          <form className="section-stack" onSubmit={submit}>
            <fieldset className="project-editor__fields section-stack" disabled={pending}>
              <label className="project-editor__field">Project name
                <input className="text-input" required maxLength={120} value={name} onChange={(event) => setName(event.currentTarget.value)} />
              </label>
              <label className="project-editor__field">Checkout path
                <input className="text-input project-path" required maxLength={4096} pattern="/.*" readOnly={Boolean(project)}
                  value={root} onChange={(event) => setRoot(event.currentTarget.value)} />
              </label>
              <fieldset className="project-editor__fields">
                <legend>Enabled harnesses</legend>
                {harnesses.map((harness) => (
                  <label className="project-editor__check" key={harness}>
                    <input type="checkbox" checked={enabledHarnesses.includes(harness)} onChange={(event) => {
                      const checked = event.currentTarget.checked;
                      setEnabledHarnesses((previous) => checked ? [...previous, harness] : previous.filter((entry) => entry !== harness));
                    }} />
                    {projectHarnessLabels[harness]}
                  </label>
                ))}
              </fieldset>
            </fieldset>
            {error ? <ErrorBanner message={error} /> : null}
            <div className="dialog-actions">
              <Dialog.Close asChild><button type="button" className="btn btn-secondary" disabled={pending}>Cancel</button></Dialog.Close>
              <button type="submit" className="btn btn-primary" disabled={pending || !name.trim()} aria-busy={pending}>
                {pending ? "Saving…" : label}
              </button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
