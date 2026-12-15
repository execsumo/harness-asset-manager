import { useRef, useState } from "react";

import { userImportRequest, type ProjectEffectRequest, type ProjectPreferenceKey } from "./actions";
import { projectEffectWriter } from "./api";
import { ProjectActionDialog, ProjectActionPicker } from "./ProjectActions";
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
