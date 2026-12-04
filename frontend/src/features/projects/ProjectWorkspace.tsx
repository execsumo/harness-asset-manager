import { useQuery } from "@tanstack/react-query";
import { useId, useState, type ReactNode } from "react";
import { Link, useParams } from "react-router-dom";

import { errorMessage } from "../../api/http";
import { ErrorBanner } from "../../components/ErrorBanner";
import { PageHeader } from "../../components/PageHeader";
import RouteLoadingPanel from "../../components/RouteLoadingPanel";
import { StatusBadge } from "../../components/ui/StatusBadge";
import { actionFitsInventory, type ProjectActions } from "./actions";
import { isProjectRemote, PROJECT_REMOTE_MESSAGE, useProjectRegistry } from "./api";
import { ProjectActionPicker } from "./ProjectActions";
import { ProjectPreferenceCopies, ProjectUserImport } from "./ProjectEffects";
import { ProjectInstall, ProjectPinnedTransfers } from "./ProjectTransfers";
import {
  PROJECT_SETTINGS_PATH, projectFamilies, projectFamilyFromSegment, projectFamilyOrder,
  projectHarnessFromSegment, projectHarnessLabels, projectKeys, projectRootLabels, projectWorkspacePath,
  readScopedProjectInventory,
  type ProjectAsset, type ProjectInventoryLocator,
  type ProjectInventoryReader, type ProjectRegistry, type ProjectTarget,
} from "./model";

const localLabels = {
  unmanaged: "Unmanaged", pinned: "Pinned", modified: "Locally modified", missing: "Missing",
  invalid: "Invalid", collision: "Collision",
} satisfies Record<ProjectAsset["localStatus"], string>;

const sourceLabels = {
  unmapped: "Source unmapped", unavailable: "Source unavailable", current: "Source current",
  update_available: "Update available",
} satisfies Record<ProjectAsset["sourceStatus"], string>;

export default function ProjectWorkspace({ readInventory, actions }: { readInventory?: ProjectInventoryReader; actions?: ProjectActions }) {
  const params = useParams();
  const registry = useProjectRegistry();
  const family = params.family === undefined ? "skills" : projectFamilyFromSegment(params.family);
  if (registry.isPending) return <RouteLoadingPanel label="Loading project…" />;
  if (registry.isError) {
    return isProjectRemote(registry.error)
      ? <p role="status">{PROJECT_REMOTE_MESSAGE}</p>
      : <ProjectReadError error={registry.error} fallback="Could not load the project." retry={() => void registry.refetch()} />;
  }

  const project = registry.data.projects.find(({ id }) => id === params.projectId);
  if (!project || !family) {
    return (
      <section className="section-stack">
        <PageHeader title={project ? "Project view unavailable" : "Project not found"} />
        <Link className="project-text-link" to={PROJECT_SETTINGS_PATH}>Manage projects</Link>
      </section>
    );
  }

  const declaredTargets = registry.data.targets.filter((target) => target.family === family);
  const enabledTargets = declaredTargets.filter((target) => project.enabledHarnesses.includes(target.harness));
  const explicitHarness = projectHarnessFromSegment(params.harness);
  const target = params.harness === undefined
    ? enabledTargets[0] ?? declaredTargets[0]
    : declaredTargets.find(({ harness }) => harness === explicitHarness);
  const harnesses = [...new Set(registry.data.targets.map(({ harness }) => harness))];
  const isEnabled = target && project.enabledHarnesses.includes(target.harness);
  const locator: ProjectInventoryLocator | undefined = target && {
    scope: { kind: "project", projectId: project.id }, harness: target.harness, family,
  };

  return (
    <>
      <div className="page-chrome section-stack">
        <PageHeader title={project.name} actions={<Link className="action-pill action-pill--md" to={PROJECT_SETTINGS_PATH}>Manage projects</Link>} />
        <code className="project-path muted-text">{project.root}</code>
        <nav className="project-links" aria-label="Project asset families">
          {projectFamilyOrder.map((nextFamily) => (
            <Link key={nextFamily} className="pill-group__pill" to={projectWorkspacePath(project.id, nextFamily, explicitHarness)}
              aria-current={family === nextFamily ? "page" : undefined}>
              {projectFamilies[nextFamily].label}
            </Link>
          ))}
        </nav>
      </div>
      <section className="section-stack" aria-label={`${projectFamilies[family].label} inventory`}>
        {harnesses.length > 1 ? (
          <nav className="project-links" aria-label="Harness">
            {harnesses.map((harness) => (
              <Link key={harness} className="pill-group__pill" to={projectWorkspacePath(project.id, family, harness)}
                aria-current={harness === (explicitHarness ?? target?.harness) ? "page" : undefined}>
                {projectHarnessLabels[harness]}
              </Link>
            ))}
          </nav>
        ) : null}
        {target ? <TargetPath target={target} /> : null}
        {project.rootStatus !== "available" ? (
          <p role="status">{projectRootLabels[project.rootStatus]}. Check the registered checkout in Settings → Projects.</p>
        ) : !target || !locator ? (
          <p role="status">This project target is unsupported.</p>
        ) : !isEnabled ? (
          <p role="status">{projectHarnessLabels[target.harness]} is disabled for this project.</p>
        ) : !readInventory ? (
          <p role="status">Project inventory is unavailable in this build.</p>
        ) : (
          <Inventory key={JSON.stringify([projectKeys.inventory(locator), project.root])} locator={locator} target={target}
            readInventory={readInventory} actions={actions} registry={registry.data} />
        )}
      </section>
    </>
  );
}

function TargetPath({ target }: { target: ProjectTarget }) {
  return (
    <p className="project-target">
      <span>{projectHarnessLabels[target.harness]}</span>
      <code className="project-path">{target.pathTemplate}</code>
      {target.verification === "pending" ? <StatusBadge label="Verification pending" tone="warning" /> : null}
    </p>
  );
}

function ProjectReadError({ error, retry, fallback }: { error: unknown; retry: () => void; fallback: string }) {
  return (
    <div className="section-stack">
      <ErrorBanner message={errorMessage(error, fallback)} />
      <div><button type="button" className="action-pill action-pill--md" onClick={retry}>Try again</button></div>
    </div>
  );
}

function Inventory({ locator, target, readInventory, actions, registry }: {
  locator: ProjectInventoryLocator;
  target: ProjectTarget;
  readInventory: ProjectInventoryReader;
  actions?: ProjectActions;
  registry: ProjectRegistry;
}) {
  const query = useQuery({
    queryKey: projectKeys.inventory(locator),
    queryFn: ({ signal }) => readScopedProjectInventory(readInventory, locator, signal),
  });
  const [selectedSlug, setSelectedSlug] = useState<string | null>(null);

  if (query.isPending) return <RouteLoadingPanel label="Loading project inventory…" />;
  if (query.isError) {
    return isProjectRemote(query.error)
      ? <p role="status">{PROJECT_REMOTE_MESSAGE}</p>
      : <ProjectReadError error={query.error} fallback="Could not load project inventory." retry={() => void query.refetch()} />;
  }

  const inventory = query.data;
  const transferEnabled = registry.transferWritesAvailable === true && !inventory.recoveryRequired;
  const options = !inventory.recoveryRequired && actions
    ? actions.getOptions({ inventory, target, registry }).filter((option) => actionFitsInventory(option, locator, inventory, target, registry)) : [];
  return (
    <>
      {inventory.recoveryRequired ? <ErrorBanner message="This checkout requires recovery before project changes can resume." /> : null}
      {actions && options.length ? <ProjectActionPicker key={JSON.stringify(options)} options={options} inventory={inventory}
        projects={registry.projects} writer={actions.writer} /> : null}
      {transferEnabled && inventory.family !== "configs" ? (
        <ProjectInstall inventory={inventory} registry={registry} readInventory={readInventory} />
      ) : null}
      {inventory.family !== "configs" && inventory.issues?.length ? (
        <ul className="project-list" aria-label="Inventory issues">
          {inventory.issues.map(({ relativePath, reason }) => (
            <li className="project-row" key={`${relativePath}:${reason}`}>
              <code className="project-path">{relativePath}</code>
              <p className="muted-text">{reason}</p>
            </li>
          ))}
        </ul>
      ) : null}
      {inventory.family === "configs" && registry.preferenceCopyWritesAvailable && !inventory.recoveryRequired ? (
        <ProjectPreferenceCopies inventory={inventory} target={target} registry={registry} />
      ) : null}
      {inventory.family === "configs" ? (
        <dl className="project-facts">
          {target.preferenceKeys.map((name) => (
            <div key={name}>
              <dt><code>{name}</code></dt>
              <dd>{inventory.values[name] === undefined ? "Not set" : String(inventory.values[name])}</dd>
            </div>
          ))}
        </dl>
      ) : inventory.items.length === 0 ? (
        <div className="empty-panel" role="status">
          <h3 className="empty-panel__title">No project {projectFamilies[inventory.family].label.toLowerCase()} found</h3>
        </div>
      ) : (
        <ul className="project-list">
          {inventory.items.map((asset) => (
            <AssetRow key={asset.locator.slug} asset={asset} selected={selectedSlug === asset.locator.slug}
              onToggle={() => setSelectedSlug(selectedSlug === asset.locator.slug ? null : asset.locator.slug)}>
              {transferEnabled && asset.pin ? <ProjectPinnedTransfers
                key={JSON.stringify([asset.pin, asset.resyncAvailable, asset.localStatus])}
                asset={asset} inventory={inventory} registry={registry} readInventory={readInventory} /> : null}
              {registry.userImportWritesAvailable && !inventory.recoveryRequired
                && (asset.localStatus === "unmanaged" || asset.localStatus === "pinned") ? (
                <ProjectUserImport asset={asset} inventory={inventory} registry={registry} />
              ) : null}
            </AssetRow>
          ))}
        </ul>
      )}
    </>
  );
}

function AssetRow({ asset, selected, onToggle, children }: {
  asset: ProjectAsset; selected: boolean; onToggle: () => void; children?: ReactNode;
}) {
  const detailsId = useId();
  return (
    <li className="project-row section-stack">
      <div className="project-row__line">
        <div className="project-row__summary">
          <button type="button" className="action-pill action-pill--md" aria-expanded={selected} aria-controls={detailsId} onClick={onToggle}>
            {asset.locator.slug}
          </button>
          <code className="project-path muted-text">{asset.relativePath}</code>
        </div>
        <div className="project-links">
          <StatusBadge label={localLabels[asset.localStatus]} tone={asset.localStatus === "pinned" ? "success" : asset.localStatus === "unmanaged" ? "neutral" : "warning"} />
          <StatusBadge label={sourceLabels[asset.sourceStatus]} tone={asset.sourceStatus === "unavailable" || asset.sourceStatus === "update_available" ? "warning" : "muted"} />
        </div>
      </div>
      {children}
      <div id={detailsId} hidden={!selected}>
        {selected ? (
          <dl className="project-facts">
            <div><dt>Origin</dt><dd>{asset.pin ? <code>{asset.pin.sourceId}</code> : "Unpinned"}</dd></div>
            {asset.pin ? <div><dt>Pinned revision</dt><dd><code>{asset.pin.revision}</code></dd></div> : null}
            {asset.availableRevision ? <div><dt>Available revision</dt><dd><code>{asset.availableRevision}</code></dd></div> : null}
            {asset.reason ? <div><dt>Details</dt><dd>{asset.reason}</dd></div> : null}
          </dl>
        ) : null}
      </div>
    </li>
  );
}
