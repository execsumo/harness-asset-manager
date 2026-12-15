import { useQueryClient } from "@tanstack/react-query";
import { useLayoutEffect, useRef, useState } from "react";

import { ApiError, errorMessage } from "../../api/http";
import { useToast } from "../../components/Toast";

import { userImportRequest, type ProjectEffectRequest, type ProjectPreferenceKey } from "./actions";
import { projectEffectWriter } from "./api";
import { ProjectActionDialog, ProjectActionPicker } from "./ProjectActions";
import type { ProjectCopy } from "./ProjectColumns";
import { adoptProjectAsset, invalidateUserImportQueries } from "./userImport";
import {
  type ProjectAsset, type ProjectAssetsInventory, type ProjectInventory,
  type ProjectRegistry, type ProjectTarget,
} from "./model";

export function ProjectPreferenceCopies({ inventory, target, registry }: {
  inventory: Extract<ProjectInventory, { family: "configs" }>;
  target: ProjectTarget;
  registry: ProjectRegistry;
}) {
  const keys = target.preferenceKeys;
  const present = keys.filter((key) => typeof inventory.values[key] === "boolean");
  const others: ProjectEffectRequest["destination"]["scope"][] = [
    { kind: "user" },
    ...registry.projects.filter(({ id, enabledHarnesses, rootStatus }) =>
      id !== inventory.scope.projectId && enabledHarnesses.includes("claude") && rootStatus === "available")
      .map(({ id }) => ({ kind: "project" as const, projectId: id })),
  ];
  const copy = (source: typeof others[number], destination: typeof others[number], selected: ProjectPreferenceKey[]): ProjectEffectRequest => ({
    operation: "copy_preferences",
    source: { scope: source, harness: "claude", family: "configs", keys: selected },
    destination: { scope: destination, harness: "claude", family: "configs", keys: selected },
  });
  const options = others.flatMap((scope) => [
    ...(keys.length ? [copy(scope, inventory.scope, keys)] : []),
    ...(present.length ? [copy(inventory.scope, scope, present)] : []),
  ]);
  return <ProjectActionPicker options={options} inventory={inventory} projects={registry.projects} writer={projectEffectWriter} />;
}

type UserImportSource = { asset: ProjectAsset; inventory: ProjectAssetsInventory; registry: ProjectRegistry; sourcePath: string };

export function ProjectUserImportDialog({ asset, inventory, registry, sourcePath, onClose, restoreFocus }: UserImportSource & {
  onClose: () => void; restoreFocus: () => void;
}) {
  return <ProjectActionDialog option={userImportRequest(asset, asset.locator.slug)} inventory={inventory} writer={projectEffectWriter}
    projects={registry.projects} importSourcePath={sourcePath} expectedSourceId={asset.pin?.sourceId} previewOnOpen
    onClose={onClose} restoreFocus={restoreFocus} />;
}

export function ProjectUserImport(props: UserImportSource) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  return <>
    <div><button ref={trigger} type="button" className="action-pill action-pill--md" aria-haspopup="dialog"
      onClick={() => setOpen(true)}>Import to User</button></div>
    {open ? <ProjectUserImportDialog {...props} onClose={() => setOpen(false)} restoreFocus={() => trigger.current?.focus()} /> : null}
  </>;
}

export function ProjectAdoptButton({ copy, label, description, onCollision }: {
  copy: ProjectCopy; label: string; description: string; onCollision: (trigger: HTMLButtonElement) => void;
}) {
  const client = useQueryClient();
  const { toast } = useToast();
  const running = useRef<AbortController>(null);
  const [pending, setPending] = useState(false);
  useLayoutEffect(() => () => running.current?.abort(), []);

  async function adopt(trigger: HTMLButtonElement) {
    if (running.current) return;
    const controller = new AbortController();
    running.current = controller;
    setPending(true);
    const { slug, family } = copy.asset.locator;
    let attemptedApply = false;
    try {
      await adoptProjectAsset(copy, slug, controller.signal, () => { attemptedApply = true; });
      if (!controller.signal.aborted) toast(`Adopted ${slug} into your User library.`);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.code === "collision") onCollision(trigger);
      else toast(`Could not adopt ${slug}. ${errorMessage(error, "Try again.")}`);
    } finally {
      // A write may have landed even if the response was lost.
      if (attemptedApply) await invalidateUserImportQueries[family](client);
      running.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }

  return <button type="button" className="action-pill action-pill--accent permission-adopt-btn"
    disabled={pending} aria-busy={pending} aria-label={description} title={description}
    onClick={(event) => void adopt(event.currentTarget)}>{pending ? "Adopting…" : label}</button>;
}
