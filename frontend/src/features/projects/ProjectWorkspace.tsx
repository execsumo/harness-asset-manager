import { useQueries } from "@tanstack/react-query";
import { createContext, useContext, useRef, useState, type ComponentType } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { errorMessage } from "../../api/http";
import { ErrorBanner } from "../../components/ErrorBanner";
import RouteLoadingPanel from "../../components/RouteLoadingPanel";
import { StatusBadge } from "../../components/ui/StatusBadge";
import { actionFitsInventory, type ProjectActions } from "./actions";
import { isProjectRemote, PROJECT_REMOTE_MESSAGE, readProjectInventory, useProjectRegistry } from "./api";
import { projectSettingsDetailPath } from "./lifecycle";
import { ProjectActionPicker } from "./ProjectActions";
import {
  CreateProjectDocument, ProjectDetailSheet, ProjectDocumentDetail, ProjectPreferencesDetail,
} from "./ProjectEditors";
import { ProjectPreferenceCopies, ProjectUserImport } from "./ProjectEffects";
import { ProjectInstall, ProjectPinnedTransfers } from "./ProjectTransfers";
import {
  projectFamilies, projectHarnessLabels, projectKeys, projectLocationRevision, projectRootLabels, readScopedProjectInventory,
  type Project, type ProjectAsset, type ProjectFamily, type ProjectInventory, type ProjectInventoryLocator,
  type ProjectInventoryReader, type ProjectRegistry, type ProjectTarget,
} from "./model";
import {
  clearAssetSelection, PROJECT_HARNESS_PARAM, PROJECT_ROW_PARAM, SCOPE_PARAM, useAssetWorkspace,
  type AssetScopeFilter,
} from "./workspace";

const localLabels = {
  unmanaged: "Unmanaged", pinned: "Pinned", modified: "Locally modified", missing: "Missing",
  invalid: "Invalid", collision: "Collision",
} satisfies Record<ProjectAsset["localStatus"], string>;

const sourceLabels = {
  unmapped: "Source unmapped", unavailable: "Source unavailable", current: "Source current",
  update_available: "Update available",
} satisfies Record<ProjectAsset["sourceStatus"], string>;

function sourceLabel(asset: ProjectAsset & { sourceMapped?: boolean | null }) {
  if (asset.sourceStatus !== "unmapped") return sourceLabels[asset.sourceStatus];
  if (asset.sourceMapped === true) return "Source mapped · unchecked";
  return asset.sourceMapped === false ? "Source unmapped" : "Source mapping unknown";
}

const scopes = [
  { value: "all", label: "All" },
  { value: "user", label: "User" },
  { value: "project", label: "Project" },
] as const;

export const ProjectWorkspaceChrome = createContext<ComponentType<{
  project: Project;
  registry: ProjectRegistry;
  family: ProjectFamily;
}> | null>(null);

type Filters = {
  search: string;
  status: string;
  harness?: string | null;
  hasUserMetadataFilter?: boolean;
  onClearFilters?: () => void;
};

type InventoryView = {
  inventory: ProjectInventory;
  locator: ProjectInventoryLocator;
  target: ProjectTarget;
};
export type ProjectTableEntry = {
  key: string;
  title: string;
  harness: ProjectTarget["harness"];
  path: string;
  status?: ProjectAsset["localStatus"];
  sourceLabel?: string;
  sourceStatus?: ProjectAsset["sourceStatus"];
  onOpen: (trigger: HTMLButtonElement) => void;
};

export function useProjectFamilyView(
  family: ProjectFamily, filters: Filters, reader: ProjectInventoryReader = readProjectInventory, actions?: ProjectActions,
) {
  const workspace = useAssetWorkspace();
  const { projectId, showProject, showUser, scope } = workspace;
  const [params, setParams] = useSearchParams();
  const registryQuery = useProjectRegistry(Boolean(projectId));
  const registry = registryQuery.isError ? undefined : registryQuery.data;
  const project = registry?.projects.find(({ id }) => id === projectId);
  const explicitHarness = params.get(PROJECT_HARNESS_PARAM);
  const targets = (registry?.targets ?? []).filter((target) => target.family === family
    && (!explicitHarness || explicitHarness === target.harness));
  const enabled = targets.filter(({ harness }) => project?.enabledHarnesses.includes(harness));
  const locators: ProjectInventoryLocator[] = showProject && project?.rootStatus === "available"
    ? enabled.map(({ harness }) => ({ scope: { kind: "project", projectId: project.id }, family, harness }))
    : [];
  const queries = useQueries({
    queries: locators.map((locator) => ({
      queryKey: projectKeys.inventory(locator),
      queryFn: ({ signal }) => readScopedProjectInventory(reader, locator, signal),
    })),
  });

  const focusTrigger = useRef<HTMLButtonElement>(null);
  const selected = params.get(PROJECT_ROW_PARAM);
  const setScope = (nextScope: AssetScopeFilter) => setParams((previous) => {
    const next = new URLSearchParams(previous);
    if (nextScope === "all") next.delete(SCOPE_PARAM);
    else next.set(SCOPE_PARAM, nextScope);
    clearAssetSelection(next, { configs: family === "configs" });
    return next;
  }, { replace: true });
  const setSelection = (rowId: string | null) => setParams((previous) => {
    const next = new URLSearchParams(previous);
    clearAssetSelection(next, { configs: family === "configs" });
    if (rowId) next.set(PROJECT_ROW_PARAM, rowId);
    return next;
  });

  const rows: ProjectTableEntry[] = [];
  let detail: { view: InventoryView; asset?: ProjectAsset; row: ProjectTableEntry } | undefined;
  const searchTerm = filters.search.trim().toLowerCase();
  const messages = [];
  const operations = [];

  for (const [index, locator] of locators.entries()) {
    const query = queries[index];
    const target = enabled[index];
    if (query.isPending) {
      messages.push(<RouteLoadingPanel key={target.harness} label="Loading project inventory…" />);
      continue;
    }
    if (query.isError) {
      messages.push(<div key={target.harness} className="section-stack">
        <ErrorBanner message={isProjectRemote(query.error) ? PROJECT_REMOTE_MESSAGE
          : `${projectHarnessLabels[target.harness]} Project inventory · ${errorMessage(query.error, "Could not load project inventory.")}`} />
        <div><button type="button" className="action-pill action-pill--md" onClick={() => void query.refetch()}>Try again</button></div>
      </div>);
      continue;
    }
    if (!project || !registry || !query.data) continue;
    const inventory = query.data;
    const view = { inventory, locator, target };
    const addRow = (title: string, path: string, matchFilters: boolean, asset?: ProjectAsset) => {
      const rowId = JSON.stringify([project.id, target.harness, family, asset?.locator.slug ?? null]);
      const row: ProjectTableEntry = {
        key: rowId, title, path, harness: target.harness,
        status: asset?.localStatus, sourceStatus: asset?.sourceStatus, sourceLabel: asset && sourceLabel(asset),
        onOpen: (trigger) => {
          focusTrigger.current = trigger;
          setSelection(rowId);
        },
      };
      if (matchFilters) rows.push(row);
      if (selected === rowId) detail = { view, asset, row };
    };
    const showHarness = !filters.harness || filters.harness === target.harness;
    const status = filters.status;
    if (inventory.family === "configs") {
      const label = projectHarnessLabels[target.harness];
      const matchesSearch = [label, target.pathTemplate, ...target.preferenceKeys].some((value) => value.toLowerCase().includes(searchTerm));
      addRow(label, target.pathTemplate, status === "all" && matchesSearch && !filters.hasUserMetadataFilter);
    } else {
      for (const asset of inventory.items) {
        const matchesStatus = status === "all" || (status === "untracked" && asset.localStatus === "unmanaged");
        const matchesSearch = `${asset.locator.slug} ${asset.relativePath}`.toLowerCase().includes(searchTerm);
        addRow(asset.locator.slug, asset.relativePath, showHarness && matchesStatus && matchesSearch && !filters.hasUserMetadataFilter, asset);
      }
    }

    operations.push(<TargetOperations key={JSON.stringify([locator, projectLocationRevision(project), project.root])}
      view={view} project={project} registry={registry} reader={reader} actions={actions} />);
  }

  const Chrome = useContext(ProjectWorkspaceChrome);
  const controls = projectId ? (
    <div className="project-links">
      <div className="pill-group" role="group" aria-label="Asset scope">
        {scopes.map(({ value, label }) => (
          <button key={value} type="button" className="pill-group__pill" data-active={scope === value} aria-pressed={scope === value}
            onClick={() => setScope(value)}>{label}</button>
        ))}
      </div>
      {project ? <span className="muted-text" title={project.root}>{project.name}</span> : null}
      {project ? <Link className="project-text-link" to={projectSettingsDetailPath(project.id)}>Manage projects</Link> : null}
      {explicitHarness && showProject ? <button type="button" className="action-pill action-pill--md"
        onClick={() => setParams((previous) => {
          const next = new URLSearchParams(previous);
          next.delete(PROJECT_HARNESS_PARAM);
          return next;
        }, { replace: true })}>Clear Project harness filter</button> : null}
    </div>
  ) : null;

  const availability = registryQuery.isPending ? "Loading projects…"
    : registryQuery.isError ? isProjectRemote(registryQuery.error) ? PROJECT_REMOTE_MESSAGE : "Could not load the Project registry."
      : !project ? "Project checkout is no longer registered."
        : project.rootStatus !== "available" ? projectRootLabels[project.rootStatus]
          : !targets.length ? "This Project target is unsupported."
            : !enabled.length ? `${targets.map(({ harness }) => projectHarnessLabels[harness]).join(", ")} disabled for this Project.`
              : null;

  const projectChrome = projectId && showProject ? (
    <>
      {project && registry && Chrome ? <Chrome project={project} registry={registry} family={family} /> : null}
      {availability ? <p role="status">{availability}</p> : null}
      {messages}
      {operations}
    </>
  ) : null;

  const projectDetail = detail && project && registry ? (
    <ProjectInventoryDetail key={JSON.stringify([detail.row.key, projectLocationRevision(project), project.root])}
      {...detail} project={project} registry={registry} reader={reader}
      onClose={() => setSelection(null)} restoreFocus={() => focusTrigger.current?.focus()} />
  ) : null;

  return {
    projectId, showProject, showUser, controls, projectChrome, projectDetail, rows,
    empty: !showUser && !availability && queries.every((query) => !query.isPending && !query.isError) && rows.length === 0
      ? <div className="section-stack">
        <p role="status">No matching Project {projectFamilies[family].label.toLowerCase()}.</p>
        {filters.onClearFilters && (searchTerm || filters.status !== "all" || filters.harness || filters.hasUserMetadataFilter) ? (
          <div><button type="button" className="action-pill action-pill--md" onClick={filters.onClearFilters}>Clear filters</button></div>
        ) : null}
      </div> : null,
  };
}

export function ProjectTableRows({ rows, columns, selectable = true }: {
  rows: ProjectTableEntry[];
  columns: number;
  selectable?: boolean;
}) {
  return rows.map((row) => (
    <tr className="matrix-table__row" key={row.key}>
      {selectable ? <td className="matrix-table__cell matrix-table__cell--checkbox" /> : null}
      <td className="matrix-table__cell" colSpan={selectable ? undefined : columns}>
        <div className="project-row__line">
          <div className="project-row__summary">
            <div className="matrix-table__name-row">
              <button type="button" className="project-asset-link matrix-table__name-text"
                aria-label={selectable ? `Open Project ${row.title} in ${projectHarnessLabels[row.harness]}` : `Open Project ${row.title} preferences`}
                onClick={(event) => row.onOpen(event.currentTarget)}>{row.title}</button>
              <StatusBadge label="Project" tone="neutral" />
            </div>
            <code className="project-path muted-text">{row.path}</code>
          </div>
          <div className="project-links">
            {row.status ? <StatusBadge label={localLabels[row.status]} tone={row.status === "pinned" ? "success" : "muted"} /> : null}
            {row.sourceLabel ? <StatusBadge label={row.sourceLabel} tone={row.sourceStatus === "update_available" ? "warning" : "muted"} /> : null}
            <span className="muted-text">{projectHarnessLabels[row.harness]}</span>
          </div>
        </div>
      </td>
      {selectable ? (
        <>
          <td className="matrix-table__cell matrix-table__cell--star" />
          {Array.from({ length: columns - 4 }, (_, index) => (
            <td className="matrix-table__cell matrix-table__cell--harness" key={index} />
          ))}
          <td className="matrix-table__cell matrix-table__cell--compact" />
          <td className="matrix-table__cell matrix-table__cell--coverage" />
        </>
      ) : null}
    </tr>
  ));
}

function TargetOperations({ view: { inventory, locator, target }, project, registry, reader, actions }: {
  view: InventoryView;
  project: Project;
  registry: ProjectRegistry;
  reader: ProjectInventoryReader;
  actions?: ProjectActions;
}) {
  const [create, setCreate] = useState(false);
  const createTrigger = useRef<HTMLButtonElement>(null);
  const canTransfer = registry.transferWritesAvailable === true && !inventory.recoveryRequired;
  const options = !inventory.recoveryRequired && actions
    ? actions.getOptions({ inventory, target, registry }).filter((option) => actionFitsInventory(option, locator, inventory, target, registry)) : [];

  return (
    <>
      {inventory.recoveryRequired ? <ErrorBanner message="This checkout requires recovery before project changes can resume." /> : null}
      {actions && options.length ? <ProjectActionPicker key={JSON.stringify(options)} options={options}
        inventory={inventory} projects={registry.projects} writer={actions.writer} /> : null}
      {inventory.family !== "configs" ? (
        <>
          {canTransfer ? (
            <div className="project-links">
              <ProjectInstall inventory={inventory} registry={registry} readInventory={reader} />
              <button type="button" className="action-pill action-pill--md" ref={createTrigger} onClick={() => setCreate(true)}>
                New Project {inventory.family === "skills" ? "skill" : inventory.family === "agents" ? "agent" : "slash command"} · {projectHarnessLabels[target.harness]}
              </button>
              {create ? (
                <ProjectDetailSheet title="Create Project file" project={project} target={target} onClose={() => setCreate(false)}
                  restoreFocus={() => createTrigger.current?.focus()}>
                  <CreateProjectDocument project={project} locator={{ ...locator, family: inventory.family }} target={target}
                    existingSlugs={new Set(inventory.items.map(({ locator: assetLocator }) => assetLocator.slug))}
                    onClose={() => setCreate(false)} />
                </ProjectDetailSheet>
              ) : null}
            </div>
          ) : null}
          {inventory.issues?.length ? (
            <ul className="project-list" aria-label="Inventory issues">
              {inventory.issues.map(({ relativePath, reason }) => (
                <li className="project-row" key={`${relativePath}:${reason}`}>
                  <code className="project-path">{relativePath}</code>
                  <p className="muted-text">{reason}</p>
                </li>
              ))}
            </ul>
          ) : null}
        </>
      ) : registry.preferenceCopyWritesAvailable && !inventory.recoveryRequired ? (
        <ProjectPreferenceCopies inventory={inventory} target={target} registry={registry} />
      ) : null}
    </>
  );
}

function ProjectInventoryDetail({ view: { inventory, locator, target }, asset, row, project, registry, reader, onClose, restoreFocus }: {
  view: InventoryView;
  row: ProjectTableEntry;
  asset?: ProjectAsset;
  project: Project;
  registry: ProjectRegistry;
  reader: ProjectInventoryReader;
  onClose: () => void;
  restoreFocus: () => void;
}) {
  return (
    <ProjectDetailSheet title={row.title} project={project} target={target} onClose={onClose} restoreFocus={restoreFocus}>
      {inventory.family === "configs" ? (
        <ProjectPreferencesDetail project={project}
          locator={{ scope: inventory.scope, harness: inventory.harness, family: inventory.family }} target={target}
          editable={registry.preferenceCopyWritesAvailable === true && !inventory.recoveryRequired} />
      ) : asset ? (
        <>
          <dl className="project-facts">
            <div><dt>Origin</dt><dd>{asset.pin ? <code>{asset.pin.sourceId}</code> : "Unpinned"}</dd></div>
            {asset.pin ? <div><dt>Pinned revision</dt><dd><code>{asset.pin.revision}</code></dd></div> : null}
            {asset.availableRevision ? <div><dt>Available revision</dt><dd><code>{asset.availableRevision}</code></dd></div> : null}
            {asset.reason ? <div><dt>Details</dt><dd>{asset.reason}</dd></div> : null}
          </dl>
          {asset.pin && registry.transferWritesAvailable && !inventory.recoveryRequired ? (
            <ProjectPinnedTransfers key={JSON.stringify([asset.pin, asset.resyncAvailable, asset.localStatus])}
              asset={asset} inventory={inventory} registry={registry} readInventory={reader} />
          ) : null}
          {registry.userImportWritesAvailable && !inventory.recoveryRequired
            && (asset.localStatus === "unmanaged" || asset.localStatus === "pinned") ? (
              <ProjectUserImport asset={asset} inventory={inventory} registry={registry} />
          ) : null}
          {asset.localStatus !== "missing" && asset.localStatus !== "invalid" && asset.localStatus !== "collision" ? (
            <ProjectDocumentDetail project={project} locator={{ ...asset.locator, scope: locator.scope }}
              relativePath={asset.locator.family === "skills" ? `${asset.relativePath}/SKILL.md` : asset.relativePath}
              editable={registry.transferWritesAvailable === true && !inventory.recoveryRequired} />
          ) : <code className="project-path">{asset.relativePath}</code>}
        </>
      ) : null}
    </ProjectDetailSheet>
  );
}
