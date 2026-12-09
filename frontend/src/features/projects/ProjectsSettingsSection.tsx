import * as Dialog from "@radix-ui/react-dialog";
import { Copy, Folder, FolderInput, FolderOutput, SlidersHorizontal } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent, type MouseEvent } from "react";
import { useLocation, useSearchParams } from "react-router-dom";

import { errorMessage } from "../../api/http";
import { ConfirmActionDialog } from "../../components/ConfirmActionDialog";
import { ErrorBanner } from "../../components/ErrorBanner";
import { MatrixHarnessIcon } from "../../components/matrix";
import { useToast } from "../../components/Toast";
import { ToggleSwitch } from "../../components/ToggleSwitch";
import { StatusBadge, type StatusBadgeTone } from "../../components/ui/StatusBadge";
import { UiTooltip } from "../../components/ui/UiTooltip";
import { isProjectRemote, PROJECT_REMOTE_MESSAGE, useChangeProjectRegistry, useProjectRegistry } from "./api";
import { useProjectsCopy } from "./i18n";
import { canRelinkProject, projectLifecycleMessage, useProjectWriteSettings, useSetProjectUserImports } from "./lifecycle";
import {
  PROJECT_SETTINGS_ANCHOR, projectHarnessLabels, projectRootLabels,
  type Project, type ProjectCreate, type ProjectHarness,
} from "./model";
import { ProjectRecoveryPanel } from "./ProjectRecoveryPanel";
import { ProjectRelinkDialog } from "./ProjectRelinkDialog";

type SaveProject = (values: ProjectCreate) => void;

/** The "Projects" section of the main Settings page. */
export function ProjectsSettingsSection() {
  const copy = useProjectsCopy();
  const headingId = useId();
  const section = useRef<HTMLElement>(null);
  const { hash } = useLocation();
  const { toast } = useToast();
  const [params, setParams] = useSearchParams();
  const [addingState, setAdding] = useState(false);
  // `?add=1` (from the old /settings/projects?add=1 link) opens the Add dialog.
  const adding = addingState || params.get("add") === "1";
  const [editingId, setEditingId] = useState<string | null>(null);
  const [relinkingId, setRelinkingId] = useState<string | null>(null);
  const [removingId, setRemovingId] = useState<string | null>(null);
  const returnFocus = useRef<HTMLButtonElement | null>(null);
  const addButton = useRef<HTMLButtonElement>(null);
  const registry = useProjectRegistry();
  const change = useChangeProjectRegistry();
  const projects = registry.isSuccess
    ? [...registry.data.projects].sort((left, right) => left.name.localeCompare(right.name, undefined, { sensitivity: "base" }))
    : undefined;
  const editing = projects?.find((project) => project.id === editingId);
  const removing = projects?.find((project) => project.id === removingId);
  const relinking = projects?.find((project) => project.id === relinkingId);
  const mutationError = change.isError ? errorMessage(change.error, copy.settings.changeFailed) : null;

  useEffect(() => {
    if (hash === `#${PROJECT_SETTINGS_ANCHOR}`) section.current?.scrollIntoView({ block: "start" });
  }, [hash]);

  function openFrom(event: MouseEvent<HTMLButtonElement>, open: () => void) {
    returnFocus.current = event.currentTarget;
    change.reset();
    open();
  }

  function restoreFocus() {
    const target = returnFocus.current;
    (target?.isConnected ? target : addButton.current)?.focus();
    returnFocus.current = null;
  }

  function closeEditor() {
    setAdding(false);
    if (params.has("add")) {
      setParams((previous) => {
        const next = new URLSearchParams(previous);
        next.delete("add");
        return next;
      }, { replace: true });
    }
    setEditingId(null);
    change.reset();
  }

  const saveProject: SaveProject = ({ name, root, enabledHarnesses }) => {
    if (adding) {
      change.mutate({ kind: "register", record: { name, root, enabledHarnesses } }, {
        onSuccess: (project) => {
          toast(copy.settings.added(project?.name ?? name));
          closeEditor();
        },
      });
    } else if (editing) {
      change.mutate({ kind: "update", projectId: editing.id, changes: { name, enabledHarnesses } }, { onSuccess: closeEditor });
    }
  };

  return (
    <section ref={section} id={PROJECT_SETTINGS_ANCHOR} className="settings-section project-settings" aria-labelledby={headingId}>
      <div className="settings-section__head">
        <h2 id={headingId} className="settings-section__heading">{copy.settings.heading}</h2>
        {projects ? (
          <button ref={addButton} type="button" className="action-pill"
            onClick={(event) => openFrom(event, () => setAdding(true))}>{copy.settings.add}</button>
        ) : null}
      </div>

      {registry.isPending ? <p className="settings-row__sub" role="status">{copy.settings.loading}</p> : null}
      {registry.isError ? isProjectRemote(registry.error)
        ? <p className="settings-row__sub" role="status">{PROJECT_REMOTE_MESSAGE}</p> : (
          <div className="project-settings__error">
            <ErrorBanner message={errorMessage(registry.error, copy.settings.loadFailed)} />
            <button type="button" className="action-pill" onClick={() => void registry.refetch()}>{copy.settings.retry}</button>
          </div>
        ) : null}
      {projects?.length === 0 ? <p className="settings-row__sub project-settings__empty">{copy.settings.empty}</p> : null}

      {projects?.length ? (
        <div className="project-settings__list">
          {projects.map((project) => (
            <div key={project.id} className="project-settings__item">
              <div className="settings-row">
                <span className="settings-row__icon"><Folder size={15} aria-hidden="true" /></span>
                <div className="settings-row__body">
                  <p className="settings-row__title project-settings__name">
                    {project.name}
                    {project.rootStatus !== "available" ? <StatusBadge label={projectRootLabels[project.rootStatus]} tone="warning" /> : null}
                  </p>
                  <span className="settings-path project-settings__path" title={project.root}>{project.root}</span>
                </div>
                <div className="settings-row__controls">
                  <ProjectHarnessLogos harnesses={project.enabledHarnesses} />
                  {canRelinkProject(project) ? (
                    <button type="button" className="project-text-action" aria-label={copy.settings.relinkLabel(project.name)}
                      onClick={(event) => openFrom(event, () => setRelinkingId(project.id))}>{copy.settings.relink}</button>
                  ) : null}
                  <button type="button" className="project-text-action" aria-label={copy.settings.editLabel(project.name)}
                    onClick={(event) => openFrom(event, () => setEditingId(project.id))}>{copy.settings.edit}</button>
                  <button type="button" className="project-text-action project-text-action--danger"
                    aria-label={copy.settings.unregisterLabel(project.name)}
                    onClick={(event) => openFrom(event, () => setRemovingId(project.id))}>{copy.settings.unregister}</button>
                </div>
              </div>
              <ProjectRecoveryPanel project={project} />
            </div>
          ))}
        </div>
      ) : null}

      {projects ? <ProjectWriteSettings /> : null}

      {registry.isSuccess && (adding || editing) ? (
        <ProjectEditor key={adding ? "new" : editing?.id} project={adding ? undefined : editing}
          harnesses={[...new Set(registry.data.targets.map(({ harness }) => harness))]}
          pending={change.isPending} error={mutationError} onClose={closeEditor} onRestoreFocus={restoreFocus}
          onSave={saveProject} />
      ) : null}
      {relinking ? <ProjectRelinkDialog key={relinking.id} project={relinking}
        onClose={() => setRelinkingId(null)} onRestoreFocus={restoreFocus} /> : null}
      <ConfirmActionDialog open={Boolean(removing)} title={copy.settings.unregisterTitle(removing?.name ?? "project")}
        description={copy.settings.unregisterDescription}
        confirmLabel={copy.settings.unregister} pendingLabel={copy.settings.unregisterPending} isPending={change.isPending}
        note={mutationError ? <ErrorBanner message={mutationError} /> : undefined}
        onOpenChange={(open) => {
          if (!open) {
            setRemovingId(null);
            change.reset();
            restoreFocus();
          }
        }}
        onConfirm={() => {
          if (!removing) return;
          change.mutate({ kind: "unregister", projectId: removing.id }, {
            onSuccess: () => {
              setRemovingId(null);
              change.reset();
              addButton.current?.focus();
            },
          });
        }} />
    </section>
  );
}

function ProjectHarnessLogos({ harnesses }: { harnesses: readonly ProjectHarness[] }) {
  const copy = useProjectsCopy();
  const names = harnesses.map((harness) => projectHarnessLabels[harness]);
  if (!harnesses.length) return <span className="settings-row__sub">{copy.settings.noHarnesses}</span>;
  return (
    <span className="project-settings__harnesses" role="img" aria-label={copy.settings.harnessesLabel(names)}>
      {harnesses.map((harness) => (
        <UiTooltip key={harness} content={projectHarnessLabels[harness]}>
          <span className="project-settings__harness">
            <MatrixHarnessIcon label={projectHarnessLabels[harness]} harness={harness} logoKey={harness} />
          </span>
        </UiTooltip>
      ))}
    </span>
  );
}

const writeCapabilities = [
  { key: "transfers", flag: "project-transfers", icon: FolderInput },
  { key: "userImports", flag: "project-user-imports", icon: FolderOutput },
  { key: "preferenceCopies", flag: "project-preference-copies", icon: SlidersHorizontal },
] as const;

function ProjectWriteSettings() {
  const copy = useProjectsCopy();
  const headingId = useId();
  const settings = useProjectWriteSettings();
  const setUserImports = useSetProjectUserImports();

  return (
    <div className="project-settings__writes" role="group" aria-labelledby={headingId}>
      <div className="project-settings__writes-head">
        <h3 id={headingId} className="project-settings__subheading">{copy.writes.heading}</h3>
        <p className="settings-row__sub">{copy.writes.subtitle}</p>
      </div>
      {settings.isPending ? <p className="settings-row__sub" role="status">{copy.writes.checking}</p> : null}
      {settings.isError ? (
        <div className="project-settings__error">
          <ErrorBanner message={projectLifecycleMessage(settings.error, copy.writes.unavailableVersion)} />
          <button type="button" className="action-pill" onClick={() => void settings.refetch()}>{copy.writes.retry}</button>
        </div>
      ) : null}
      {setUserImports.isError ? (
        <ErrorBanner message={projectLifecycleMessage(setUserImports.error, copy.writes.saveFailed)} />
      ) : null}
      {settings.isSuccess ? writeCapabilities.map(({ key, flag, icon: Icon }) => {
        const { available, configured, reason } = settings.data[key];
        const text = copy.writes.capabilities[key];
        const state: { label: string; tone: StatusBadgeTone; command?: string } =
          reason === "available" && available ? { label: copy.writes.on, tone: "success" }
            : reason === "disabled" ? { label: copy.writes.off, tone: "muted", command: `ham project-writes --enable-${flag}` }
              : reason === "restart_required" ? { label: copy.writes.restart, tone: "warning", command: copy.writes.restartCommand }
                : { label: copy.writes.unavailable, tone: "muted" };
        return (
          <div key={key} className="settings-row" data-configured={configured ? "true" : undefined}>
            <span className="settings-row__icon"><Icon size={15} aria-hidden="true" /></span>
            <div className="settings-row__body">
              <p className="settings-row__title">{text.title}</p>
              <p className="settings-row__sub">{text.description}</p>
            </div>
            <div className="settings-row__controls">
              {key === "userImports" && reason !== "unavailable" ? (
                <>
                  {reason === "restart_required" ? <StatusBadge label={state.label} tone={state.tone} /> : null}
                  <ToggleSwitch checked={available} disabled={setUserImports.isPending}
                    label={available ? copy.writes.on : copy.writes.off} ariaLabel={text.title}
                    pendingLabel={copy.writes.saving} onCheckedChange={(enabled) => setUserImports.mutate(enabled)} />
                </>
              ) : (
                <>
                  {state.command ? <CommandChip command={state.command} /> : null}
                  <StatusBadge label={state.label} tone={state.tone} />
                </>
              )}
            </div>
          </div>
        );
      }) : null}
    </div>
  );
}

function CommandChip({ command }: { command: string }) {
  const copy = useProjectsCopy();
  const { toast } = useToast();
  return (
    <span className="project-command">
      <code className="project-command__text">{command}</code>
      <UiTooltip content={copy.writes.copy(command)}>
        <button type="button" className="project-command__copy" aria-label={copy.writes.copy(command)}
          onClick={() => {
            void navigator.clipboard?.writeText(command).then(
              () => toast(copy.writes.copied),
              () => toast(copy.writes.copyFailed),
            );
          }}>
          <Copy size={13} aria-hidden="true" />
        </button>
      </UiTooltip>
    </span>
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
