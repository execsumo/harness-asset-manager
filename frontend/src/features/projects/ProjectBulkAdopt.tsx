import * as Dialog from "@radix-ui/react-dialog";
import { useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { errorMessage } from "../../api/http";
import { BulkActionBar } from "../../components/BulkActionBar";
import { ErrorBanner } from "../../components/ErrorBanner";
import { LoadingSpinner } from "../../components/LoadingSpinner";
import { useToast } from "../../components/Toast";
import { invalidateAgentsQueries } from "../agents/public";
import { invalidateSkillsQueries } from "../skills/public";
import { invalidateSlashCommandQueries } from "../slash-commands/public";
import { previewMatches, sameLocator, userImportRequest } from "./actions";
import { projectEffectWriter } from "./api";
import { canImportCopy, type ProjectColumnsModel, type ProjectCopy, type ProjectOnlyEntry, type ProjectRowSelection } from "./ProjectColumns";
import { projectHarnessLabels, projectSlugPattern, PROJECT_SETTINGS_PATH } from "./model";

// The server keeps 32 outstanding import reviews, including reviews in other tabs.
const BATCH_SIZE = 20;
const slugRegex = new RegExp(`^${projectSlugPattern}$`);
const invalidate = { agents: invalidateAgentsQueries, skills: invalidateSkillsQueries, slash_commands: invalidateSlashCommandQueries };

type Candidate = { slug: string; sources: ProjectCopy[] };
type Draft = Candidate & { sourceIndex: number; userSlug: string };

function sourceKey(copy: ProjectCopy): string {
  return `${copy.project.id}:${copy.target.harness}`;
}

function sourceLabel(copy: ProjectCopy): string {
  return `${copy.project.name} · ${projectHarnessLabels[copy.target.harness]}`;
}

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
  const focusFallback = useRef<HTMLElement | null>(null);
  return <>
    {bulk.chosen.length > 0 ? <BulkActionBar selectedCount={bulk.chosen.length + userCount} pending={null}
      selectionSummary={userCount ? `${userCount} User · ${bulk.chosen.length} project selected` : `${bulk.chosen.length} project selected`}
      onClear={() => { bulk.clear(); clearUsers(); }} showHarnessActions={false} showDestructiveAction={false}
      onDelete={async () => {}} destructive={{ actionLabel: "", confirmTitle: "", confirmDescription: "" }}
      extraActions={<>
        {enabled ? <button ref={trigger} type="button" className="bulk-bar__action"
          onClick={(event) => {
            focusFallback.current = event.currentTarget.closest("main")?.querySelector<HTMLElement>(".matrix-table thead [role=checkbox]")
              ?? document.querySelector<HTMLElement>(".matrix-table thead [role=checkbox]");
            setReview(bulk.chosen);
          }}>Adopt project assets ({bulk.chosen.length})</button>
          : <Link to={PROJECT_SETTINGS_PATH}>Turn on Imports to User</Link>}
        {userCount > 0 ? <span>Only project rows are included. Deselect them to use User actions.</span> : null}
      </>} /> : null}
    {review && <BulkAdoptDialog candidates={review} enabled={enabled} onApplied={bulk.remove}
      onClose={() => setReview(undefined)} restoreFocus={() => (trigger.current ?? focusFallback.current)?.focus()} />}
  </>;
}

function BulkAdoptDialog({ candidates, enabled, onApplied, onClose, restoreFocus }: {
  candidates: Candidate[]; enabled: boolean; onApplied: (slugs: string[]) => void; onClose: () => void; restoreFocus: () => void;
}) {
  const client = useQueryClient();
  const { toast } = useToast();
  const [drafts, setDrafts] = useState<Draft[]>(() => candidates.map((item) => ({ ...item, sourceIndex: 0, userSlug: item.slug })));
  const [batch, setBatch] = useState(0);
  const [adopting, setAdopting] = useState(false);
  const [banner, setBanner] = useState<{ tone: "info" | "warning"; text: string } | null>(null);
  const [errorBySlug, setErrorBySlug] = useState<ReadonlyMap<string, string>>(() => new Map());
  const running = useRef<AbortController>(null);
  const applying = useRef(false);
  const statusRef = useRef<HTMLParagraphElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const batchCount = Math.ceil(drafts.length / BATCH_SIZE);
  const activeBatch = Math.min(batch, Math.max(0, batchCount - 1));
  const current = drafts.slice(activeBatch * BATCH_SIZE, (activeBatch + 1) * BATCH_SIZE);

  const slugCounts = new Map<string, number>();
  for (const { userSlug } of current) {
    const key = userSlug.toLowerCase();
    slugCounts.set(key, (slugCounts.get(key) ?? 0) + 1);
  }
  const rowErrors = new Map<string, string>();
  for (const { slug, userSlug } of current) {
    if (!slugRegex.test(userSlug)) {
      rowErrors.set(slug, "Use lowercase letters, numbers, hyphens, or underscores.");
    } else if ((slugCounts.get(userSlug.toLowerCase()) ?? 0) > 1) {
      rowErrors.set(slug, "User slug must be unique in this batch.");
    }
  }
  const valid = rowErrors.size === 0 && current.length > 0;

  const firstSingle = current[0]?.sources[0];
  const singleSharedSource = firstSingle && current.every(({ sources }) => sources.length === 1 && sourceKey(sources[0]) === sourceKey(firstSingle))
    ? sourceLabel(firstSingle)
    : null;

  const multiSourceItems = current.filter(({ sources }) => sources.length > 1);
  const sharedMultiSources = multiSourceItems.length >= 2
    ? multiSourceItems[0].sources
        .filter((candidate) => multiSourceItems.every(({ sources }) => sources.some((item) => sourceKey(item) === sourceKey(candidate))))
        .map((copy) => ({ key: sourceKey(copy), label: sourceLabel(copy) }))
    : [];
  const selectedSharedKey = sharedMultiSources.length >= 2
    && multiSourceItems.every(({ sources, sourceIndex }) => sourceKey(sources[sourceIndex]) === sourceKey(multiSourceItems[0].sources[multiSourceItems[0].sourceIndex]))
    ? sourceKey(multiSourceItems[0].sources[multiSourceItems[0].sourceIndex])
    : "";

  useLayoutEffect(() => () => running.current?.abort(), []);
  useLayoutEffect(() => {
    if (banner?.tone === "warning" && listRef.current) listRef.current.scrollTop = 0;
    if (banner) statusRef.current?.focus();
  }, [banner]);

  function clearErrors(slugs: readonly string[]) {
    setErrorBySlug((previous) => {
      if (!slugs.some((slug) => previous.has(slug))) return previous;
      const next = new Map(previous);
      for (const slug of slugs) next.delete(slug);
      return next;
    });
  }

  function updateDraft(slug: string, change: Partial<Pick<Draft, "sourceIndex" | "userSlug">>) {
    setDrafts((all) => all.map((draft) => draft.slug === slug ? { ...draft, ...change } : draft));
    clearErrors([slug]);
  }

  function applySharedSource(key: string) {
    if (!key) return;
    const changed = new Map<string, number>();
    for (const { slug, sources, sourceIndex } of current) {
      const index = sources.findIndex((copy) => sourceKey(copy) === key);
      if (index >= 0 && index !== sourceIndex) changed.set(slug, index);
    }
    setDrafts((all) => all.map((draft) => {
      const sourceIndex = changed.get(draft.slug);
      return sourceIndex === undefined ? draft : { ...draft, sourceIndex };
    }));
    clearErrors([...changed.keys()]);
  }

  async function adoptBatch() {
    if (!enabled || !valid || running.current) return;
    const controller = new AbortController();
    running.current = controller;
    applying.current = true;
    setAdopting(true);
    setBanner(null);
    const applied: string[] = [];
    const failures = new Map<string, string>();
    const attemptedFamilies = new Set<keyof typeof invalidate>();
    clearErrors(current.map(({ slug }) => slug));
    try {
      for (const { slug, sources, sourceIndex, userSlug } of current) {
        if (controller.signal.aborted) break;
        const { asset, inventory, project } = sources[sourceIndex];
        const request = userImportRequest(asset, userSlug);
        try {
          const preview = await projectEffectWriter.preview(project.id, request, controller.signal);
          if (preview.operation !== "import_to_user" || !previewMatches(request, preview, inventory)
            || (asset.pin && preview.pin.sourceId !== asset.pin.sourceId) || !preview.token
            || !(Date.parse(preview.expiresAt) > Date.now())) {
            throw new Error("The preview is invalid or expired.");
          }
          if (controller.signal.aborted) break;
          if (!(Date.parse(preview.expiresAt) > Date.now())) {
            throw new Error("The preview expired. Retry this asset.");
          }
          attemptedFamilies.add(asset.locator.family);
          const result = await projectEffectWriter.apply(project.id, { token: preview.token }, request);
          if (!result.affected.some(({ locator, resultingDigest }) => sameLocator(locator, preview.destination)
            && resultingDigest === preview.pin.installedDigest)) {
            throw new Error("HAM could not verify the result. Check the User library before retrying.");
          }
          applied.push(slug);
        } catch (error) {
          failures.set(slug, errorMessage(error, "Could not adopt asset."));
        }
      }
      if (!controller.signal.aborted) {
        if (applied.length > 0) onApplied(applied);
        const appliedSet = new Set(applied);
        const nextDrafts = drafts.filter((draft) => !appliedSet.has(draft.slug));
        if (nextDrafts.length === 0) {
          toast(`Adopted ${applied.length} ${applied.length === 1 ? "asset" : "assets"} into your User library.`);
          onClose();
          return;
        }
        setDrafts(nextDrafts);
        // Removing successes compacts this batch; its failures still start at the same offset.
        setBatch(Math.min(activeBatch, Math.ceil(nextDrafts.length / BATCH_SIZE) - 1));
        if (failures.size === 0) {
          setBanner({
            tone: "info",
            text: `Adopted ${applied.length} ${applied.length === 1 ? "asset" : "assets"} into your User library. ${nextDrafts.length} remaining.`,
          });
        } else {
          setErrorBySlug((previous) => new Map([...previous, ...failures]));
          setBanner({
            tone: "warning",
            text: applied.length > 0
              ? `Adopted ${applied.length} ${applied.length === 1 ? "asset" : "assets"} into your User library. ${failures.size} could not be adopted.`
              : `Could not adopt ${failures.size} ${failures.size === 1 ? "asset" : "assets"}.`,
          });
        }
      }
    } finally {
      running.current = null;
      applying.current = false;
      setAdopting(false);
      // An apply can write successfully even when its response is lost or unverifiable.
      for (const family of attemptedFamilies) void invalidate[family](client);
    }
  }

  const stopDismiss = (event: Event) => { if (applying.current) event.preventDefault(); };
  const hasFailures = errorBySlug.size > 0;
  const currentHasFailures = current.some(({ slug }) => errorBySlug.has(slug));
  const actionLabel = adopting
    ? "Adopting…"
    : currentHasFailures
      ? `Adopt ${current.length} remaining`
      : `Adopt ${current.length} ${current.length === 1 ? "asset" : "assets"}`;

  return <Dialog.Root open onOpenChange={(open) => { if (!open && !applying.current) onClose(); }}>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className="dialog-content adopt-dialog" onEscapeKeyDown={stopDismiss} onInteractOutside={stopDismiss}
        onCloseAutoFocus={(event) => { event.preventDefault(); restoreFocus(); }}>
        <div className="dialog-header dialog-header--split">
          <div>
            <Dialog.Title className="dialog-title">Adopt project assets</Dialog.Title>
            <Dialog.Description className="dialog-subtitle">
              Copy selected assets into your User library. Existing User assets and project files won't change.
            </Dialog.Description>
          </div>
          <Dialog.Close className="dialog-close-btn" aria-label="Close" disabled={adopting}>
            <X size={16} aria-hidden="true" />
          </Dialog.Close>
        </div>

        {!enabled && <ErrorBanner message="Turn on Imports to User in Settings to continue." />}
        {banner ? (
          <p ref={statusRef} tabIndex={-1} role="status" className="adopt-dialog__status" data-tone={banner.tone}>
            {banner.text}
          </p>
        ) : null}

        <form className="dialog-form adopt-dialog__form" onSubmit={(event) => event.preventDefault()}>
          {(singleSharedSource || sharedMultiSources.length >= 2 || batchCount > 1) ? (
            <div className="adopt-dialog__meta">
              {singleSharedSource ? (
                <span>Source: <strong>{singleSharedSource}</strong></span>
              ) : sharedMultiSources.length >= 2 ? (
                <label className="adopt-dialog__shared-source">
                  <span>Source</span>
                  <select className="form-field__select adopt-row__source" aria-label="Source for all"
                    disabled={adopting} value={selectedSharedKey} onChange={(event) => applySharedSource(event.currentTarget.value)}>
                    {!selectedSharedKey && <option value="">Mixed sources</option>}
                    {sharedMultiSources.map(({ key, label }) => <option key={key} value={key}>{label}</option>)}
                  </select>
                </label>
              ) : <span />}
              {batchCount > 1 && (
                <label className="adopt-dialog__shared-source">
                  <span>Batch</span>
                  <select className="form-field__select adopt-row__source" disabled={adopting} value={activeBatch}
                    onChange={(event) => setBatch(Number(event.currentTarget.value))}>
                    {Array.from({ length: batchCount }, (_, index) => <option key={index} value={index}>Batch {index + 1} of {batchCount}</option>)}
                  </select>
                </label>
              )}
            </div>
          ) : null}

          <div className="adopt-dialog__cols" aria-hidden="true">
            <span>Asset</span>
            <span>User slug</span>
          </div>

          <div ref={listRef} className="adopt-dialog__list ui-scrollbar">
            {current.map(({ slug, sources, sourceIndex, userSlug }) => {
              const validationError = rowErrors.get(slug);
              const serverError = errorBySlug.get(slug);
              const rowError = validationError ?? serverError;
              return (
                <div key={slug} className="adopt-row" data-invalid={Boolean(rowError) || undefined}>
                  <div className="adopt-row__asset">
                    <span className="adopt-row__name" title={slug}>{slug}</span>
                    {sources.length > 1 ? (
                      <select className="form-field__select adopt-row__source" aria-label={`Source for ${slug}`}
                        disabled={adopting} value={sourceIndex}
                        onChange={(event) => updateDraft(slug, { sourceIndex: Number(event.currentTarget.value) })}>
                        {sources.map((copy, index) => <option key={sourceKey(copy)} value={index}>{sourceLabel(copy)}</option>)}
                      </select>
                    ) : !singleSharedSource && sources[0] ? (
                      <span className="adopt-row__source-tag">{sourceLabel(sources[0])}</span>
                    ) : null}
                  </div>
                  <input className="form-field__input adopt-row__input" aria-label={`User slug for ${slug}`}
                    value={userSlug} disabled={adopting} required maxLength={128} pattern={projectSlugPattern}
                    aria-invalid={Boolean(rowError) || undefined}
                    onChange={(event) => updateDraft(slug, { userSlug: event.currentTarget.value })} />
                  {rowError ? <p className="adopt-row__error" role="alert">{rowError}</p> : null}
                </div>
              );
            })}
          </div>

          <div className="dialog-footer">
            <Dialog.Close asChild>
              <button className="btn btn-secondary" type="button" disabled={adopting}>
                {hasFailures || banner ? "Done" : "Cancel"}
              </button>
            </Dialog.Close>
            <button className="btn btn-primary" type="button" disabled={!enabled || !valid || adopting}
              onClick={() => void adoptBatch()}>
              {adopting ? <LoadingSpinner size="sm" label="Adopting assets" /> : null}
              {actionLabel}
            </button>
          </div>
        </form>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
