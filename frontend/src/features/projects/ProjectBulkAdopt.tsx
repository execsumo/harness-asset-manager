import * as Dialog from "@radix-ui/react-dialog";
import { useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { ApiError, errorMessage } from "../../api/http";
import { BulkActionBar } from "../../components/BulkActionBar";
import { invalidateAgentsQueries } from "../agents/public";
import { invalidateSkillsQueries } from "../skills/public";
import { invalidateSlashCommandQueries } from "../slash-commands/public";
import { previewMatches, sameLocator, userImportRequest, type ProjectActionPreview, type ProjectUserImportRequest } from "./actions";
import { projectEffectWriter } from "./api";
import { canImportCopy, type ProjectColumnsModel, type ProjectCopy, type ProjectOnlyEntry, type ProjectRowSelection } from "./ProjectColumns";
import { projectHarnessLabels, projectSlugPattern, PROJECT_SETTINGS_PATH } from "./model";

// The server keeps 32 outstanding import reviews, including reviews in other tabs.
const BATCH_SIZE = 20;
const slugRegex = new RegExp(`^${projectSlugPattern}$`);
const invalidate = { agents: invalidateAgentsQueries, skills: invalidateSkillsQueries, slash_commands: invalidateSlashCommandQueries };

type Candidate = { slug: string; sources: ProjectCopy[] };
type Draft = Candidate & { sourceIndex: number; userSlug: string };
type Review = { slug: string; projectId: string; request: ProjectUserImportRequest; sourceLabel: string; preview: Exclude<ProjectActionPreview, { operation: "copy_preferences" }> };
type Outcome = { slug: string; message: string };

export function useProjectBulkSelection(model: ProjectColumnsModel, visible: readonly ProjectOnlyEntry[]) {
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set());
  const candidates = visible.flatMap(({ slug, projects }) => {
    const sources = projects.flatMap(({ id }) => model.copies(slug, id)).filter(canImportCopy);
    return sources.length ? [{ slug, sources }] : [];
  });
  const chosen = candidates.filter(({ slug }) => selected.has(slug));
  const selection: ProjectRowSelection = {
    selectable: new Set(candidates.map(({ slug }) => slug)),
    checked: new Set(chosen.map(({ slug }) => slug)),
    toggle: (slug) => setSelected((current) => {
      const next = new Set(current);
      if (!next.delete(slug)) next.add(slug);
      return next;
    }),
  };
  return { selection, chosen, clear: () => setSelected(new Set()),
    remove: (slugs: readonly string[]) => setSelected((current) => {
      const next = new Set(current);
      for (const slug of slugs) next.delete(slug);
      return next;
    }),
  };
}

export function ProjectBulkActions({ bulk, enabled, userCount, clearUsers }: {
  bulk: ReturnType<typeof useProjectBulkSelection>; enabled: boolean; userCount: number; clearUsers: () => void;
}) {
  const [review, setReview] = useState<Candidate[]>();
  const trigger = useRef<HTMLButtonElement>(null);
  return <>
    {bulk.chosen.length > 0 ? <BulkActionBar selectedCount={bulk.chosen.length + userCount} pending={null}
      onClear={() => { bulk.clear(); clearUsers(); }} showHarnessActions={false} showDestructiveAction={false}
      onDelete={async () => {}} destructive={{ actionLabel: "", confirmTitle: "", confirmDescription: "" }}
      extraActions={<>
        {enabled ? <button ref={trigger} type="button" className="bulk-bar__action"
          onClick={() => setReview(bulk.chosen)}>Adopt project assets ({bulk.chosen.length})</button>
          : <Link to={PROJECT_SETTINGS_PATH}>Turn on Imports to User</Link>}
        {userCount > 0 ? <span>Only project rows are included. Deselect them to use User actions.</span> : null}
      </>} /> : null}
    {review && <BulkAdoptDialog candidates={review} enabled={enabled} onApplied={bulk.remove}
      onClose={() => setReview(undefined)} restoreFocus={() => trigger.current?.focus()} />}
  </>;
}

function BulkAdoptDialog({ candidates, enabled, onApplied, onClose, restoreFocus }: {
  candidates: Candidate[]; enabled: boolean; onApplied: (slugs: string[]) => void; onClose: () => void; restoreFocus: () => void;
}) {
  const client = useQueryClient();
  const [drafts, setDrafts] = useState<Draft[]>(() => candidates.map((item) => ({ ...item, sourceIndex: 0, userSlug: item.slug })));
  const [batch, setBatch] = useState(0);
  const [step, setStep] = useState<"choose" | "previewing" | "review" | "applying" | "done">("choose");
  const [reviews, setReviews] = useState<Review[]>([]);
  const [issues, setIssues] = useState<Outcome[]>([]);
  const [appliedCount, setAppliedCount] = useState(0);
  const running = useRef<AbortController>(null);
  const applying = useRef(false);
  const stepMessage = useRef<HTMLParagraphElement>(null);
  const batchCount = Math.ceil(drafts.length / BATCH_SIZE);
  const current = drafts.slice(batch * BATCH_SIZE, (batch + 1) * BATCH_SIZE);
  const valid = current.every(({ userSlug }) => slugRegex.test(userSlug))
    && new Set(current.map(({ userSlug }) => userSlug.toLowerCase())).size === current.length;
  const busy = step === "previewing" || step === "applying";

  useLayoutEffect(() => () => running.current?.abort(), []);
  useLayoutEffect(() => {
    if (step === "review" || step === "done") stepMessage.current?.focus();
  }, [step]);

  function updateDraft(slug: string, change: Partial<Pick<Draft, "sourceIndex" | "userSlug">>) {
    setDrafts((all) => all.map((draft) => draft.slug === slug ? { ...draft, ...change } : draft));
  }

  async function preview() {
    if (!enabled || !valid || running.current) return;
    const controller = new AbortController();
    running.current = controller;
    setStep("previewing");
    const ready: Review[] = [];
    const blocked: Outcome[] = [];
    try {
      for (const { slug, sources, sourceIndex, userSlug } of current) {
        if (controller.signal.aborted) return;
        const { asset, inventory, project, target } = sources[sourceIndex];
        const request = userImportRequest(asset, userSlug);
        try {
          const result = await projectEffectWriter.preview(project.id, request, controller.signal);
          if (result.operation !== "import_to_user" || !previewMatches(request, result, inventory)
            || (asset.pin && result.pin.sourceId !== asset.pin.sourceId) || !result.token
            || !(Date.parse(result.expiresAt) > Date.now())) throw new Error("The preview is invalid or expired.");
          ready.push({ slug, projectId: project.id, request, preview: result,
            sourceLabel: `${project.name} · ${projectHarnessLabels[target.harness]}` });
        } catch (error) {
          blocked.push({ slug, message: errorMessage(error, "Could not preview adoption.") });
        }
      }
      if (!controller.signal.aborted) {
        setReviews(ready);
        setIssues(blocked);
        setStep("review");
      }
    } finally {
      running.current = null;
    }
  }

  async function apply() {
    if (!enabled || step !== "review" || !reviews.length || running.current) return;
    const controller = new AbortController();
    running.current = controller;
    applying.current = true;
    setStep("applying");
    const applied: string[] = [];
    const failures: Outcome[] = [];
    try {
      for (const { slug, projectId, request, preview } of reviews) {
        if (controller.signal.aborted) break;
        try {
          if (!(Date.parse(preview.expiresAt) > Date.now())) throw new Error("The preview expired. Review this asset again.");
          const result = await projectEffectWriter.apply(projectId, { token: preview.token }, request).catch(async (error: unknown) => {
            // The first successful import can create a shared destination or receipt directory,
            // invalidating sibling previews. Renew only the exact change already reviewed.
            if (!applied.length || controller.signal.aborted || !(error instanceof ApiError) || error.code !== "stale_preview") throw error;
            const bound = { ...request, revision: preview.pin.revision };
            const fresh = await projectEffectWriter.preview(projectId, bound, controller.signal);
            if (fresh.operation !== "import_to_user" || fresh.effect !== "create" || !sameLocator(fresh.destination, preview.destination)
              || fresh.destinationPath !== preview.destinationPath || fresh.pin.revision !== preview.pin.revision
              || fresh.pin.installedDigest !== preview.pin.installedDigest || fresh.rendererVersion !== preview.rendererVersion
              || (request.revision && fresh.pin.sourceId !== preview.pin.sourceId)
              || !fresh.token || !(Date.parse(fresh.expiresAt) > Date.now())) {
              throw new Error("The reviewed import changed. Review this asset again.");
            }
            if (controller.signal.aborted) throw error;
            return projectEffectWriter.apply(projectId, { token: fresh.token }, bound);
          });
          if (!result.affected.some(({ locator, resultingDigest }) => sameLocator(locator, preview.destination)
            && resultingDigest === preview.pin.installedDigest)) {
            throw new Error("HAM could not verify the result. Check the User library before retrying.");
          }
          applied.push(slug);
        } catch (error) {
          failures.push({ slug, message: errorMessage(error, "Could not apply adoption.") });
        }
      }
      if (!controller.signal.aborted) {
        onApplied(applied);
        setAppliedCount(applied.length);
        setIssues((previous) => [...previous, ...failures]);
        setStep("done");
      }
    } finally {
      running.current = null;
      applying.current = false;
      void invalidate[reviews[0].request.destination.family](client);
    }
  }

  const stopDismiss = (event: Event) => { if (applying.current) event.preventDefault(); };
  return <Dialog.Root open onOpenChange={(open) => { if (!open && !applying.current) onClose(); }}>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className="dialog-content project-editor" onEscapeKeyDown={stopDismiss} onInteractOutside={stopDismiss}
        onCloseAutoFocus={(event) => { event.preventDefault(); restoreFocus(); }}>
        <Dialog.Title className="dialog-title">Adopt project assets</Dialog.Title>
        <Dialog.Description className="dialog-description">Copy selected assets into your User library. Existing User assets and project files won't change.</Dialog.Description>
        {!enabled && <p role="alert">Turn on Imports to User in Settings to continue.</p>}
        {(step === "choose" || step === "previewing") && <form className="section-stack"
          onSubmit={(event) => { event.preventDefault(); void preview(); }}>
          <fieldset className="project-editor__fields" disabled={busy}>
            <legend>Source copies and User destinations</legend>
            {batchCount > 1 && <label className="project-editor__field">Batch
              <select className="text-input" value={batch} onChange={(event) => setBatch(Number(event.currentTarget.value))}>
                {Array.from({ length: batchCount }, (_, index) => <option key={index} value={index}>Batch {index + 1} of {batchCount}</option>)}
              </select>
            </label>}
            {current.map(({ slug, sources, sourceIndex, userSlug }) => <fieldset key={slug} className="project-editor__fields">
              <legend>{slug}</legend>
              <label className="project-editor__field">Source for {slug}
                <select className="text-input" value={sourceIndex} onChange={(event) => updateDraft(slug, { sourceIndex: Number(event.currentTarget.value) })}>
                  {sources.map(({ project, target }, index) => <option key={`${project.id}:${target.harness}`} value={index}>
                    {project.name} · {projectHarnessLabels[target.harness]}
                  </option>)}
                </select>
              </label>
              <label className="project-editor__field">User slug for {slug}
                <input className="text-input" value={userSlug} required maxLength={128} pattern={projectSlugPattern}
                  onChange={(event) => updateDraft(slug, { userSlug: event.currentTarget.value })} />
              </label>
            </fieldset>)}
          </fieldset>
          {!valid && <p>Enter a valid, unique User slug for each asset in this batch.</p>}
          <div className="dialog-actions">
            <Dialog.Close asChild><button className="btn btn-secondary" type="button">Cancel</button></Dialog.Close>
            <button className="btn btn-primary" type="submit" disabled={!enabled || !valid || busy}>
              {busy ? "Preparing review…" : `Review ${current.length} ${current.length === 1 ? "asset" : "assets"}`}
            </button>
          </div>
        </form>}
        {(step === "review" || step === "applying") && <div className="section-stack">
          <p ref={stepMessage} tabIndex={-1} role="status">{step === "applying" ? "Adopting assets…" : `${reviews.length} ready to adopt.`}</p>
          {reviews.length > 0 && <ul aria-label="Ready to adopt">
            {reviews.map(({ slug, sourceLabel, preview }) => <li key={slug}><strong>{slug}</strong> · {sourceLabel}
              <div>User destination: <code className="project-path">{preview.destinationPath}</code></div>
            </li>)}
          </ul>}
          <div className="dialog-actions">
            <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => { setIssues([]); setStep("choose"); }}>Back</button>
            <button type="button" className="btn btn-primary" disabled={!enabled || busy || !reviews.length}
              onClick={() => void apply()}>Adopt {reviews.length} {reviews.length === 1 ? "asset" : "assets"}</button>
          </div>
        </div>}
        {step === "done" && <>
          <p ref={stepMessage} tabIndex={-1} role="status">Adopted {appliedCount} {appliedCount === 1 ? "asset" : "assets"} into your User library.</p>
          <Dialog.Close asChild><button className="btn btn-primary" type="button">Done</button></Dialog.Close>
        </>}
        {issues.length > 0 && <section aria-label="Not adopted" className="section-stack">
          <p>Not adopted ({issues.length})</p>
          <ul>{issues.map(({ slug, message }) => <li key={slug}><strong>{slug}</strong>: {message}</li>)}</ul>
        </section>}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
