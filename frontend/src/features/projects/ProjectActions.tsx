import * as Dialog from "@radix-ui/react-dialog";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from "react";

import { errorMessage } from "../../api/http";
import { ErrorBanner } from "../../components/ErrorBanner";
import { useToast } from "../../components/Toast";
import { invalidateAgentsQueries } from "../agents/public";
import { CONFIGS_KEYS } from "../configs/api/queries";
import { invalidateSkillsQueries } from "../skills/public";
import { invalidateSlashCommandQueries } from "../slash-commands/public";
import {
  previewMatches, projectAnchor, sameLocator, type ProjectActionLocator, type ProjectActionPreview,
  type ProjectActionRequest, type ProjectPreferenceKey, type ProjectWriter,
} from "./actions";
import { projectHarnessLabels, projectKeys, projectSlugPattern, type ProjectInventory, type ProjectRegistry } from "./model";
import { ProjectTransferCollision } from "./transferApi";

const slugRegex = new RegExp(`^${projectSlugPattern}$`);
const labels = { install: "Install", update: "Sync from source", resync: "Restore pinned revision", import_to_user: "Import to User", copy_preferences: "Copy preferences" };
const effects = { create: "Create", replace: "Replace", link: "Link existing files", patch: "Patch selected preferences", no_change: "No changes" };

function actionLabel(option: ProjectActionRequest): string {
  return option.operation === "install" && option.linkExisting ? "Link existing files" : labels[option.operation];
}

export function describeLocator(locator: ProjectActionLocator, projects: ProjectRegistry["projects"], detailed = false): string {
  const scope = locator.scope;
  if (scope.kind === "user" && locator.family !== "configs") {
    return `User canonical store / ${projectHarnessLabels[locator.harness]} / ${locator.slug}`;
  }
  const project = scope.kind === "project" && projects.find(({ id }) => id === scope.projectId);
  const name = project ? (detailed ? `${project.name} (${project.root})` : project.name)
    : scope.kind === "project" ? scope.projectId : "User";
  const asset = locator.family === "configs" ? "settings.json" : locator.slug;
  return `${name} / ${projectHarnessLabels[locator.harness]} / ${asset}`;
}

function describeOption(option: ProjectActionRequest, projects: ProjectRegistry["projects"]): string {
  const source = option.source && describeLocator(option.source, projects);
  const destination = describeLocator(option.destination, projects);
  const revision = option.operation !== "copy_preferences" && option.revision;
  return `${actionLabel(option)} · ${source ? `${source} → ` : ""}${destination}${revision ? ` · ${revision.slice(0, 19)}` : ""}`;
}

export function ProjectActionPicker({ options, inventory, projects, writer }: {
  options: readonly ProjectActionRequest[];
  inventory: ProjectInventory;
  projects: ProjectRegistry["projects"];
  writer: ProjectWriter;
}) {
  const [selection, setSelection] = useState("");
  const [review, setReview] = useState<{ key: string; writer: ProjectWriter } | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const choices = new Map(options.map((option) => [JSON.stringify(option), option]));
  const option = choices.get(selection);
  const reviewedOption = review?.writer === writer ? choices.get(review.key) : undefined;
  if (!choices.size) return null;

  return (
    <div className="project-links">
      <label className="project-editor__field project-action-choice">Project change
        <select className="text-input" value={option ? selection : ""} onChange={(event) => {
          setSelection(event.currentTarget.value);
          setReview(null);
        }}>
          <option value="" disabled>Select a change</option>
          {[...choices].map(([key, choice]) => <option key={key} value={key}>{describeOption(choice, projects)}</option>)}
        </select>
      </label>
      <button ref={trigger} type="button" className="action-pill action-pill--md action-pill--accent" disabled={!option}
        onClick={() => setReview({ key: selection, writer })}>Review change</button>
      {reviewedOption ? <ProjectActionDialog key={review?.key} option={reviewedOption} inventory={inventory} writer={writer} projects={projects}
        onClose={() => setReview(null)} restoreFocus={() => trigger.current?.focus()} /> : null}
    </div>
  );
}

type Step = { kind: "choose"; error?: string } | { kind: "previewing" }
  | { kind: "review"; preview: ProjectActionPreview; request: ProjectActionRequest }
  | { kind: "collision"; details: ProjectTransferCollision["details"] }
  | { kind: "applying"; preview: ProjectActionPreview };

export function ProjectActionDialog({ option, inventory, writer, projects, expectedSourceId, previewOnOpen = false, importSourcePath, onClose, restoreFocus }: {
  option: ProjectActionRequest;
  inventory: ProjectInventory;
  writer: ProjectWriter;
  projects: ProjectRegistry["projects"];
  expectedSourceId?: string;
  previewOnOpen?: boolean;
  importSourcePath?: string;
  onClose: () => void;
  restoreFocus: () => void;
}) {
  const client = useQueryClient();
  const { toast } = useToast();
  const [step, setStep] = useState<Step>({ kind: "choose" });
  const [selectedKeys, setSelectedKeys] = useState<ProjectPreferenceKey[]>([]);
  const importing = option.operation === "import_to_user";
  const [userSlug, setUserSlug] = useState(importing ? option.destination.slug : "");
  const validSlug = slugRegex.test(userSlug);
  const [confirmed, setConfirmed] = useState(false);
  const attempt = useRef<AbortController | null>(null);
  const applyPending = useRef(false);
  const projectId = projectAnchor(option);
  const preview = step.kind === "review" || step.kind === "applying" ? step.preview : undefined;
  const collision = step.kind === "collision" ? step.details : undefined;
  const needsConfirmation = option.operation === "resync" || preview?.effect === "replace";
  const pin = inventory.family !== "configs"
    ? inventory.items.find(({ locator }) => sameLocator(locator, option.destination))?.pin : undefined;

  // Abort the preview and suppress asynchronous UI updates as soon as the dialog leaves the scope.
  useLayoutEffect(() => () => attempt.current?.abort(), []);

  function dismiss() {
    if (applyPending.current) return;
    attempt.current?.abort();
    onClose();
  }

  const previewOnMount = useEffectEvent((controller: AbortController) => {
    void loadPreview(option, controller);
  });
  useEffect(() => {
    if (!previewOnOpen) return;
    const controller = new AbortController();
    previewOnMount(controller);
    return () => {
      controller.abort();
      if (attempt.current === controller) attempt.current = null;
    };
  }, [previewOnOpen]);

  function requestPreview() {
    if (step.kind !== "choose" || attempt.current) return;
    let request = option;
    if (option.operation === "import_to_user") {
      if (!validSlug) return;
      request = { ...option, destination: { ...option.destination, slug: userSlug } };
    } else if (option.operation === "copy_preferences") {
      if (!selectedKeys.length) return;
      request = { ...option, source: { ...option.source, keys: selectedKeys }, destination: { ...option.destination, keys: selectedKeys } };
    }
    void loadPreview(request, new AbortController());
  }

  async function loadPreview(request: ProjectActionRequest, controller: AbortController) {
    if (!projectId) return;
    attempt.current = controller;
    setConfirmed(false);
    setStep({ kind: "previewing" });
    try {
      const next = await writer.preview(projectId, request, controller.signal);
      if (controller.signal.aborted) return;
      if (!previewMatches(request, next, inventory) || (expectedSourceId
        && (next.operation === "copy_preferences" || next.pin.sourceId !== expectedSourceId))) {
        throw new Error("The preview does not match the selected change.");
      }
      if (!next.token || !(Date.parse(next.expiresAt) > Date.now())) throw new Error("This preview expired. Request a new preview.");
      setStep({ kind: "review", preview: next, request });
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ProjectTransferCollision && sameLocator(request.destination, error.details.destination)) {
        setStep({ kind: "collision", details: error.details });
      } else {
        setStep({ kind: "choose", error: errorMessage(error, "Could not preview the change.") });
      }
    } finally {
      if (attempt.current === controller && !controller.signal.aborted) attempt.current = null;
    }
  }

  async function applyPreview() {
    if (!projectId || step.kind !== "review" || step.preview.effect === "no_change"
      || (needsConfirmation && !confirmed) || applyPending.current) return;
    const { preview } = step;
    if (!previewMatches(step.request, preview, inventory)) {
      setStep({ kind: "choose", error: "The selected destination changed. Request a new preview." });
      return;
    }
    if (!(Date.parse(preview.expiresAt) > Date.now())) {
      setStep({ kind: "choose", error: "This preview expired. Request a new preview." });
      return;
    }
    const controller = new AbortController();
    attempt.current = controller;
    applyPending.current = true;
    setStep({ kind: "applying", preview });
    try {
      const request = {
        token: preview.token,
        ...(preview.effect === "replace" && confirmed ? { confirmReplacement: true } : {}),
      };
      const effect = step.request;
      const result = effect.operation === "import_to_user" || effect.operation === "copy_preferences"
        ? await writer.apply(projectId, request, effect)
        : await writer.apply(projectId, request);
      const affected = result.affected.find(({ locator }) => sameLocator(locator, preview.destination));
      if (!affected || ((expectedSourceId || preview.operation === "import_to_user") && preview.operation !== "copy_preferences"
        && affected.resultingDigest !== preview.pin.installedDigest)) {
        throw new Error("The writer did not confirm the previewed destination. Check its current state before trying again.");
      }
      if (!controller.signal.aborted) {
        toast(preview.operation === "import_to_user" ? "Imported to the User library." : "Project change applied.");
        onClose();
      }
    } catch (error) {
      if (!controller.signal.aborted) setStep({ kind: "choose", error: errorMessage(error, "Could not apply the change. Preview it again before retrying.") });
    } finally {
      applyPending.current = false;
      if (attempt.current === controller) attempt.current = null;
      // A dispatched write may finish after navigation or report a conflict after publishing.
      const destination = preview.destination;
      const { scope, harness, family } = destination;
      if (scope.kind === "project") {
        const locator = { scope, harness, family };
        void client.invalidateQueries({ queryKey: projectKeys.inventory(locator), exact: true });
        void client.invalidateQueries({
          queryKey: projectKeys.edit(locator, destination.family === "configs" ? undefined : destination.slug), exact: true,
        });
      } else if (family === "configs") {
        void client.invalidateQueries({ queryKey: CONFIGS_KEYS.list() });
      } else {
        const invalidate = {
          agents: invalidateAgentsQueries,
          skills: invalidateSkillsQueries,
          slash_commands: invalidateSlashCommandQueries,
        };
        void invalidate[family](client);
      }
    }
  }

  const applying = step.kind === "applying";
  const preventWhileApplying = (event: Event) => { if (applyPending.current) event.preventDefault(); };
  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open) dismiss(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="dialog-content project-editor" onEscapeKeyDown={preventWhileApplying}
          onInteractOutside={preventWhileApplying} onCloseAutoFocus={(event) => { event.preventDefault(); restoreFocus(); }}>
          <Dialog.Title className="dialog-title">{actionLabel(option)}</Dialog.Title>
          <Dialog.Description className="dialog-description">
            {importing ? "Copy this asset into your User library. The project files won't change." : "Review the source and destination before applying this change."}
          </Dialog.Description>
          <div className="section-stack">
            <dl className="project-facts">
              <div><dt>Source</dt><dd>{option.source ? describeLocator(option.source, projects, true) : (
                <>{option.operation === "resync" ? "Pinned snapshot" : "Mapped origin"}{pin ? <> · <code>{pin.sourceId}</code></> : null}</>
              )}</dd>
                {importSourcePath ? <dd><code className="project-path">{importSourcePath}</code></dd> : null}</div>
              <div><dt>Destination</dt><dd>{importing ? "User library" : describeLocator(option.destination, projects, true)}</dd>
                {preview || collision ? <dd><code className="project-path">{preview?.destinationPath ?? collision?.destinationPath}</code></dd> : null}</div>
              {!importing && option.operation !== "copy_preferences" ? <div><dt>Revision</dt>
                <dd><code>{option.operation === "resync" ? pin?.revision : option.revision}</code></dd></div> : null}
            </dl>
            {importing ? <label className="project-editor__field">
              User slug
              <input className="text-input" value={userSlug} required maxLength={128} pattern={projectSlugPattern}
                disabled={applying || step.kind === "previewing"} onChange={(event) => {
                  setUserSlug(event.currentTarget.value);
                  setStep({ kind: "choose" });
                }} />
            </label> : null}
            {option.operation === "copy_preferences" && !preview ? (
              <fieldset className="project-editor__fields" disabled={step.kind !== "choose"}>
                <legend>Preferences to copy</legend>
                {option.destination.keys.map((key) => <label key={key} className="project-editor__check">
                  <input type="checkbox" checked={selectedKeys.includes(key)} onChange={(event) => {
                    const checked = event.currentTarget.checked;
                    setSelectedKeys((keys) => checked ? [...keys, key] : keys.filter((item) => item !== key));
                  }} />
                  <code>{key}</code>
                </label>)}
              </fieldset>
            ) : null}
            {preview ? <PreviewDetails preview={preview} /> : null}
            {collision ? (
              <section className="section-stack" aria-label="Occupied destination">
                <ErrorBanner message={collision.error} />
                {collision.diff ? <pre className="project-preview-diff ui-scrollbar" aria-label="File diff" tabIndex={0}>{collision.diff}</pre>
                  : <p>The files match, but the destination is occupied.</p>}
              </section>
            ) : null}
            {step.kind === "choose" && step.error ? <ErrorBanner message={step.error} /> : null}
            {preview && preview.effect !== "no_change" && needsConfirmation ? (
              <label className="project-editor__check">
                <input type="checkbox" checked={confirmed} disabled={applying} onChange={(event) => setConfirmed(event.currentTarget.checked)} />
                {option.operation === "resync" ? "Restore the pinned revision at this destination" : "Replace the current files at this destination"}
              </label>
            ) : null}
            <div className="dialog-actions">
              <Dialog.Close asChild><button type="button" className="btn btn-secondary" disabled={applying}>
                {preview?.effect === "no_change" || collision ? "Close" : "Cancel"}
              </button></Dialog.Close>
              {preview ? (preview.effect !== "no_change" ? <button type="button" className="btn btn-primary"
                disabled={applying || (needsConfirmation && !confirmed)} aria-busy={applying} onClick={() => void applyPreview()}>
                {importing ? (applying ? "Importing…" : "Import asset") : (applying ? "Applying…" : "Apply change")}
              </button> : null) : collision ? null : (
                <button type="button" className="btn btn-primary" aria-busy={step.kind === "previewing"}
                  disabled={step.kind === "previewing" || (importing && !validSlug) || (option.operation === "copy_preferences" && !selectedKeys.length)}
                  onClick={requestPreview}>{step.kind === "previewing" ? "Loading preview…" : importing ? "Review import" : "Preview change"}</button>
              )}
            </div>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function PreviewDetails({ preview }: { preview: ProjectActionPreview }) {
  if (preview.operation === "import_to_user") {
    const count = preview.fileChanges?.length ?? 0;
    return count ? <p>{count === 1 ? "1 file will be copied." : `${count} files will be copied.`}</p> : null;
  }

  return (
    <section className="section-stack" aria-label="Preview">
      <p>{effects[preview.effect]}</p>
      {preview.operation === "copy_preferences" ? (
        <dl className="project-facts">
          {preview.changes.map(({ key, before, after }) => (
            <div key={key}><dt><code>{key}</code></dt><dd>Before {before === null ? "not set" : String(before)} → after {String(after)}</dd></div>
          ))}
        </dl>
      ) : (
        <>
          <dl className="project-facts">
            <div><dt>Installed digest</dt><dd><code>{preview.pin.installedDigest}</code></dd></div>
          </dl>
          {preview.diff ? <pre className="project-preview-diff ui-scrollbar" aria-label="File diff" tabIndex={0}>{preview.diff}</pre> : null}
          {preview.localChanges == null ? null : (
            <section className="section-stack" aria-label="Local changes since the pin">
              <h4>Local changes since the pin</h4>
              {preview.localChanges.length ? <dl className="project-facts">
                {preview.localChanges.map(({ path, before, after }) => (
                  <div key={path}>
                    <dt><code>{path}</code></dt>
                    <dd>Before {before ? <><code>{before.digest}</code> ({before.size} bytes{before.executable ? ", executable" : ""})</> : "absent"}</dd>
                    <dd>Local {after ? <><code>{after.digest}</code> ({after.size} bytes{after.executable ? ", executable" : ""})</> : "absent"}</dd>
                  </div>
                ))}
              </dl> : <p>No local file changes.</p>}
            </section>
          )}
        </>
      )}
    </section>
  );
}
