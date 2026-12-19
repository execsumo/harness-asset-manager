import * as Dialog from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import { useCallback, useLayoutEffect, useRef, useState, type ReactNode } from "react";

import { errorMessage } from "../api/http";
import { useToast } from "./Toast";

export function BulkAdoptionDialog({ title, description, pending, canClose, onClose, restoreFocus, children }: {
  title: string;
  description: string;
  pending: boolean;
  canClose: () => boolean;
  onClose: () => void;
  restoreFocus: () => void;
  children: ReactNode;
}) {
  const preventDismiss = (event: Event) => { if (!canClose()) event.preventDefault(); };
  return <Dialog.Root open onOpenChange={(open) => { if (!open && canClose()) onClose(); }}>
    <Dialog.Portal>
      <Dialog.Overlay className="dialog-overlay" />
      <Dialog.Content className="dialog-content adopt-dialog" onEscapeKeyDown={preventDismiss} onInteractOutside={preventDismiss}
        onCloseAutoFocus={(event) => { event.preventDefault(); restoreFocus(); }}>
        <div className="dialog-header dialog-header--split">
          <div>
            <Dialog.Title className="dialog-title">{title}</Dialog.Title>
            <Dialog.Description className="dialog-subtitle">{description}</Dialog.Description>
          </div>
          <Dialog.Close className="dialog-close-btn" aria-label="Close" disabled={pending}>
            <X size={16} aria-hidden="true" />
          </Dialog.Close>
        </div>
        {children}
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}

interface AdoptionItem {
  id: string;
  label: string;
}

interface AdoptionFailure extends AdoptionItem { reason: string }
type Outcome = { adopted: number; failures: AdoptionFailure[] };
type Progress = { total: number | null; processed: number; outcome?: Outcome; error?: string };

/** Start directly from the bulk action. Keep failures visible and selected for review or retry. */
export function useBulkAdoption(singular: string, plural: string) {
  const [progress, setProgress] = useState<Progress>();
  const { toast } = useToast();
  const running = useRef<AbortController>(null);
  const focus = useRef<{ trigger: HTMLElement; fallback: HTMLElement | null }>(null);
  const statusRef = useRef<HTMLParagraphElement>(null);
  const result = progress?.outcome;
  const error = progress?.error;
  const pending = Boolean(progress && !result && !error);
  useLayoutEffect(() => () => running.current?.abort(), []);
  useLayoutEffect(() => { if (result || error) statusRef.current?.focus(); }, [result, error]);

  const run = useCallback(async (
    trigger: HTMLElement, total: number | null,
    task: (signal: AbortSignal, update: (processed: number) => void) => Promise<Outcome>,
  ) => {
    if (total === 0 || running.current) return;
    const controller = new AbortController();
    running.current = controller;
    focus.current = {
      trigger,
      fallback: trigger.closest("main")?.querySelector<HTMLElement>(".matrix-table thead [role=checkbox]")
        ?? document.querySelector<HTMLElement>(".matrix-table thead [role=checkbox]"),
    };
    setProgress({ total, processed: 0 });
    try {
      const outcome = await task(controller.signal, (processed) => {
        if (!controller.signal.aborted) setProgress({ total, processed });
      });
      if (controller.signal.aborted) return;
      if (outcome.failures.length) setProgress({ total, processed: 0, outcome });
      else {
        toast(outcome.adopted ? `Adopted ${outcome.adopted} ${outcome.adopted === 1 ? singular : plural}.`
          : `No ${plural} needed adopting.`);
        setProgress(undefined);
      }
    } catch (cause) {
      if (!controller.signal.aborted) setProgress({ total, processed: 0, error: errorMessage(cause, `Could not adopt ${plural}.`) });
    } finally {
      running.current = null;
    }
  }, [plural, singular, toast]);

  function start<Item extends AdoptionItem>(
    trigger: HTMLElement, items: readonly Item[], adopt: (item: Item) => Promise<void>, onAdopted: (ids: ReadonlySet<string>) => void,
  ) {
    return run(trigger, items.length, async (signal, update) => {
      const succeeded = new Set<string>();
      const failures: AdoptionFailure[] = [];
      for (const item of items) {
        signal.throwIfAborted();
        try {
          await adopt(item);
          succeeded.add(item.id);
        } catch (cause) {
          failures.push({ id: item.id, label: item.label, reason: errorMessage(cause, "Try again.") });
        }
        update(succeeded.size + failures.length);
      }
      if (!signal.aborted) onAdopted(succeeded);
      return { adopted: succeeded.size, failures };
    });
  }

  function startBatch(trigger: HTMLElement, adopt: () => Promise<Outcome>) {
    return run(trigger, null, adopt);
  }

  const failures = result?.failures ?? [];
  const total = (result?.adopted ?? 0) + failures.length;
  const dialog = progress ? <BulkAdoptionDialog title={`Adopt ${plural}`} description={`Add the selected ${plural} to your User library.`}
    pending={pending} canClose={() => !running.current} onClose={() => setProgress(undefined)} restoreFocus={() => {
      const previous = focus.current;
      if (previous) (previous.trigger.isConnected && !previous.trigger.matches(":disabled") ? previous.trigger : previous.fallback)?.focus();
    }}>
    <p ref={statusRef} tabIndex={-1} role="status" className="adopt-dialog__status" data-tone={pending ? undefined : "warning"}>
      {result ? `Adopted ${result.adopted} of ${total} ${total === 1 ? singular : plural}. ${failures.length} could not be adopted.`
        : error ?? (progress.total === null ? `Adopting ${plural}…` : `Adopting ${plural}: ${progress.processed} of ${progress.total} processed.`)}
    </p>
    {!pending ? <>
      {failures.length > 0 ? <ul className="adopt-dialog__list adopt-dialog__failures ui-scrollbar" aria-label="Failed adoptions">
        {failures.map(({ id, label, reason }) => <li key={id} className="adopt-row" data-invalid="true">
          <strong className="adopt-row__name">{label}</strong>
          <p className="adopt-row__error">{reason}</p>
        </li>)}
      </ul> : null}
      <div className="dialog-footer">
        <button type="button" className="btn btn-secondary" onClick={() => setProgress(undefined)}>Done</button>
      </div>
    </> : null}
  </BulkAdoptionDialog> : null;

  return { start, startBatch, pending, dialog };
}
