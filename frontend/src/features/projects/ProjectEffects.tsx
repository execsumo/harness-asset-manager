import { useRef, useState } from "react";

import { type ProjectEffectRequest, type ProjectPreferenceKey } from "./actions";
import { projectEffectWriter } from "./api";
import { ProjectActionDialog, ProjectActionPicker } from "./ProjectActions";
import {
  projectSlugPattern, type ProjectAsset, type ProjectAssetsInventory, type ProjectInventory,
  type ProjectRegistry, type ProjectTarget,
} from "./model";

const slugRegex = new RegExp(`^${projectSlugPattern}$`);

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

export function ProjectUserImport({ asset, inventory, registry, initiallyOpen = false }: {
  asset: ProjectAsset;
  inventory: ProjectAssetsInventory;
  registry: ProjectRegistry;
  initiallyOpen?: boolean;
}) {
  const [open, setOpen] = useState(initiallyOpen);
  const [slug, setSlug] = useState(asset.locator.slug);
  const [review, setReview] = useState<ProjectEffectRequest>();
  const trigger = useRef<HTMLButtonElement>(null);
  const reviewTrigger = useRef<HTMLButtonElement>(null);

  function startReview() {
    if (!slugRegex.test(slug)) return;
    setReview({
      operation: "import_to_user",
      source: asset.locator,
      destination: { ...asset.locator, scope: { kind: "user" }, slug },
      ...(asset.pin ? { revision: asset.pin.revision } : {}),
    });
  }

  return (
    <div className="section-stack">
      <div><button ref={trigger} type="button" className="action-pill action-pill--md" aria-expanded={open}
        onClick={() => setOpen(!open)}>Import to User</button></div>
      {open ? (
        <form className="project-links" onSubmit={(event) => { event.preventDefault(); startReview(); }}>
          <label className="project-editor__field">
            User slug
            <input className="text-input" value={slug} required maxLength={128} pattern={projectSlugPattern}
              onChange={(event) => setSlug(event.currentTarget.value)} />
          </label>
          <button ref={reviewTrigger} type="submit" className="action-pill action-pill--md action-pill--accent"
            disabled={!slugRegex.test(slug)}>Review import</button>
          <button type="button" className="action-pill action-pill--md"
            onClick={() => { setOpen(false); trigger.current?.focus(); }}>Cancel import</button>
        </form>
      ) : null}
      {review ? <ProjectActionDialog option={review} inventory={inventory} writer={projectEffectWriter}
        projects={registry.projects} expectedSourceId={asset.pin?.sourceId} previewOnOpen onClose={() => setReview(undefined)}
        restoreFocus={() => reviewTrigger.current?.focus()} /> : null}
    </div>
  );
}
