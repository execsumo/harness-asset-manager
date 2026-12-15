import { useQueries } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, Folder, Plus, Settings } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";

import { CardSelectCheckbox } from "../../components/cards/CardSelectCheckbox";
import { MatrixHarnessIcon } from "../../components/matrix";
import { OverflowTooltipText } from "../../components/ui/OverflowTooltipText";
import { UiTooltip } from "../../components/ui/UiTooltip";
import { isProjectRemote, readProjectInventory, useProjectRegistry } from "./api";
import { useProjectsCopy } from "./i18n";
import { CreateProjectDocument, ProjectDetailSheet, ProjectDocumentDetail } from "./ProjectEditors";
import { ProjectUserImport, ProjectUserImportDialog } from "./ProjectEffects";
import { ProjectInstallForm, ProjectPinnedTransfers } from "./ProjectTransfers";
import {
  PROJECT_SETTINGS_PATH, projectHarnessLabels, projectKeys, projectLocationRevision, projectRootLabels,
  isObservedProjectFamily, isObservedProjectInventory, readScopedProjectInventory,
  type Project, type ProjectAsset, type ProjectAssetsInventory, type ProjectHarness,
  type ProjectInventoryLocator, type ProjectInventoryReader, type ProjectObservedAsset, type ProjectObservedFamily,
  type ProjectObservedTarget, type ProjectRegistry, type ProjectTarget,
} from "./model";

export type ProjectAssetFamily = ProjectAssetsInventory["family"];
export type ProjectColumnFamily = ProjectAssetFamily | ProjectObservedFamily;

/** One discovered copy of an asset: a slug inside one project, for one harness. */
export interface ProjectCopy {
  project: Project;
  target: ProjectTarget;
  inventory: ProjectAssetsInventory;
  asset: ProjectAsset;
}

interface ProjectObservedCopy {
  kind: "observed";
  project: Project;
  target: Pick<ProjectTarget, "harness">;
  asset: ProjectObservedAsset;
}

type ProjectColumnCopy = ProjectCopy | ProjectObservedCopy;

function isObservedCopy(copy: ProjectColumnCopy): copy is ProjectObservedCopy {
  return "kind" in copy && copy.kind === "observed";
}

export interface ProjectColumn {
  project: Project;
  /** Family targets enabled for this project. */
  targets: (ProjectTarget | ProjectObservedTarget)[];
  status: "ready" | "loading" | "unavailable" | "incomplete";
  reason?: string;
}

export interface ProjectOnlyEntry {
  slug: string;
  projects: Project[];
  /** Display name when the stable row ID is not a human-readable slug. */
  name?: string;
  /** Description of the first copy that has one. */
  description?: string;
}

export type ProjectSortKey = { project: string };

/** The slug a Skill row is known by in projects: its package folder, not its display name. */
export function skillProjectSlug(row: { slug?: string | null; name: string }): string {
  return row.slug || row.name;
}

/** Agents: a managed ref is the slug; an unmanaged ref is `<harness>/<slug>`. */
export function agentProjectSlug(entry: { ref: string }): string {
  return entry.ref.slice(entry.ref.lastIndexOf("/") + 1);
}

export function isProjectSortKey(key: unknown): key is ProjectSortKey {
  return typeof key === "object" && key !== null && "project" in key;
}

const localStatusLabels = {
  unmanaged: "Unmanaged", pinned: "Pinned", modified: "Locally modified", missing: "Missing",
  invalid: "Invalid", collision: "Collision",
} satisfies Record<ProjectAsset["localStatus"], string>;

function copyStatus(asset: ProjectAsset): { tone: "warning" | "danger"; label: string } | null {
  if (asset.localStatus === "invalid" || asset.localStatus === "collision" || asset.localStatus === "missing") {
    return { tone: "danger", label: localStatusLabels[asset.localStatus] };
  }
  if (asset.localStatus === "modified") return { tone: "warning", label: localStatusLabels.modified };
  if (asset.sourceStatus === "update_available") return { tone: "warning", label: "Update available" };
  return null;
}

export function canImportCopy(copy: ProjectColumnCopy): copy is ProjectCopy {
  return !isObservedCopy(copy) && !copy.inventory.recoveryRequired
    && (copy.asset.localStatus === "unmanaged" || copy.asset.localStatus === "pinned");
}

type Overlay =
  | { kind: "copy"; copy: ProjectCopy; action?: "import" | "sync" }
  | { kind: "observed"; copy: ProjectObservedCopy }
  | { kind: "install"; slug: string; project: Project }
  | { kind: "create"; project: Project };

export interface ProjectColumnsModel {
  family: ProjectColumnFamily;
  registry?: ProjectRegistry;
  columns: ProjectColumn[];
  transfersEnabled: boolean;
  copies: (slug: string, projectId: string) => ProjectColumnCopy[];
  projectOnly: (userNames: ReadonlySet<string>, search: string, filtersActive: boolean) => ProjectOnlyEntry[];
  presence: (slug: string, projectId: string) => number;
  openCopy: (copy: ProjectColumnCopy, trigger: HTMLElement, action?: "import" | "sync") => void;
  openInstall: (slug: string, project: Project, trigger: HTMLElement) => void;
  /** Whether a new asset can be created in this project right now. */
  canCreate: (projectId: string) => boolean;
  /** Whether an empty cell in this project's column can open an install. */
  canInstall: (projectId: string) => boolean;
  openCreate: (project: Project, trigger: HTMLElement) => void;
  /** Notices about unreadable or recovering projects; render above the matrix. */
  notices: ReactNode;
  /** The open project detail or install sheet. */
  overlay: ReactNode;
}

function isWritableTarget(target: ProjectTarget | ProjectObservedTarget): target is ProjectTarget {
  return !isObservedProjectFamily(target.family);
}

function byName(left: Project, right: Project) {
  return left.name.localeCompare(right.name, undefined, { sensitivity: "base" }) || left.id.localeCompare(right.id);
}

/**
 * Loads every registered project's inventory for one asset family and indexes the
 * copies by slug, so a family matrix can render one column per project.
 */
export function useProjectColumns(
  family: ProjectColumnFamily, reader: ProjectInventoryReader = readProjectInventory,
): ProjectColumnsModel {
  const copy = useProjectsCopy();
  const registryQuery = useProjectRegistry();
  const registry = registryQuery.isSuccess ? registryQuery.data : undefined;
  const projects = useMemo(() => [...(registry?.projects ?? [])].sort(byName), [registry]);

  const observed = isObservedProjectFamily(family);
  const plan = useMemo(() => {
    const targets: (ProjectTarget | ProjectObservedTarget)[] = (observed ? registry?.observedTargets : registry?.targets) ?? [];
    return projects.map((project) => ({
      project,
      targets: targets.filter((target) => target.family === family && project.enabledHarnesses.includes(target.harness)),
    }));
  }, [projects, registry, family, observed]);
  const locators = plan.flatMap(({ project, targets }) => {
    if (project.rootStatus !== "available") return [];
    // Some observed harnesses declare multiple source files; inventory reads all of them at once.
    const inventoryTargets = observed ? [...new Map(targets.map((target) => [target.harness, target])).values()] : targets;
    return inventoryTargets.map((target) => ({
      project, target,
      locator: { scope: { kind: "project", projectId: project.id }, harness: target.harness, family } satisfies ProjectInventoryLocator<ProjectColumnFamily>,
    }));
  });
  const queries = useQueries({
    queries: locators.map(({ locator }) => ({
      queryKey: projectKeys.inventory(locator),
      queryFn: ({ signal }: { signal: AbortSignal }) => readScopedProjectInventory(reader, locator, signal),
    })),
  });

  const index = new Map<string, Map<string, ProjectColumnCopy[]>>();
  const notices: ReactNode[] = [];
  const loading = new Set<string>();
  const incomplete = new Set<string>();
  locators.forEach(({ project, target }, position) => {
    const query = queries[position];
    if (query.isPending) {
      loading.add(project.id);
      return;
    }
    if (query.isError || !query.data || query.data.family === "configs") {
      if (observed) incomplete.add(project.id);
      notices.push(
        <li key={`${project.id}:${target.harness}:error`} className="project-notice">
          <span>{isProjectRemote(query.error) ? copy.notices.unavailable(project.name, "available only when connected locally")
            : copy.notices.loadFailed(project.name, projectHarnessLabels[target.harness])}</span>
          <button type="button" className="project-notice__action" onClick={() => void query.refetch()}>{copy.notices.retry}</button>
        </li>,
      );
      return;
    }
    const inventory = query.data;
    if (inventory.recoveryRequired) {
      notices.push(
        <li key={`${project.id}:${target.harness}:recovery`} className="project-notice">
          <span>{copy.notices.recovery(project.name)}</span>
          <Link className="project-notice__action" to={`${PROJECT_SETTINGS_PATH}`}>{copy.notices.openSettings}</Link>
        </li>,
      );
    }
    if (inventory.issues?.length) {
      if (observed) incomplete.add(project.id);
      notices.push(
        <li key={`${project.id}:${target.harness}:issues`} className="project-notice">
          <details>
            <summary>{copy.notices.issues(project.name, inventory.issues.length)}</summary>
            <ul className="project-notice__issues">
              {inventory.issues.map(({ relativePath, reason }) => (
                <li key={`${relativePath}:${reason}`}><code className="project-path">{relativePath}</code> — {reason}</li>
              ))}
            </ul>
          </details>
        </li>,
      );
    }
    let bySlug = index.get(project.id);
    if (!bySlug) {
      bySlug = new Map();
      index.set(project.id, bySlug);
    }
    const add = (slug: string, entry: ProjectColumnCopy) => {
      const list = bySlug.get(slug) ?? [];
      list.push(entry);
      bySlug.set(slug, list);
    };
    if (isObservedProjectInventory(inventory)) {
      for (const asset of inventory.items) add(asset.id, { kind: "observed", project, target, asset });
    } else if (isWritableTarget(target)) {
      for (const asset of inventory.items) add(asset.locator.slug, { project, target, inventory, asset });
    }
  });
  for (const { project } of plan) {
    if (project.rootStatus !== "available") {
      notices.push(
        <li key={`${project.id}:root`} className="project-notice">
          <span>{copy.notices.unavailable(project.name, projectRootLabels[project.rootStatus])}</span>
          <Link className="project-notice__action" to={PROJECT_SETTINGS_PATH}>{copy.notices.openSettings}</Link>
        </li>,
      );
    }
  }

  const columns: ProjectColumn[] = plan.map(({ project, targets }) => ({
    project, targets,
    status: project.rootStatus !== "available" ? "unavailable" : loading.has(project.id) ? "loading"
      : incomplete.has(project.id) ? "incomplete" : "ready",
    reason: project.rootStatus !== "available" ? projectRootLabels[project.rootStatus] : undefined,
  }));

  const [overlay, setOverlay] = useState<Overlay | null>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const transfersEnabled = !observed && registry?.transferWritesAvailable === true;
  const openCopy = useCallback((next: ProjectColumnCopy, from: HTMLElement, action?: "import" | "sync") => {
    if (isObservedCopy(next)) {
      if (action || !observed) return;
      trigger.current = from;
      setOverlay({ kind: "observed", copy: next });
    } else if (!observed) {
      trigger.current = from;
      setOverlay({ kind: "copy", copy: next, action });
    }
  }, [observed]);
  const openInstall = useCallback((slug: string, project: Project, from: HTMLElement) => {
    if (!transfersEnabled) return;
    trigger.current = from;
    setOverlay({ kind: "install", slug, project });
  }, [transfersEnabled]);
  const openCreate = useCallback((project: Project, from: HTMLElement) => {
    if (!transfersEnabled) return;
    trigger.current = from;
    setOverlay({ kind: "create", project });
  }, [transfersEnabled]);
  const close = () => setOverlay(null);
  const restoreFocus = () => {
    if (trigger.current?.isConnected) trigger.current.focus();
    trigger.current = null;
  };

  const copies = (slug: string, projectId: string) => index.get(projectId)?.get(slug) ?? [];

  // Loaded, writable inventories of one project for this family, one per enabled harness.
  const writableViews = (projectId: string) => (plan.find(({ project }) => project.id === projectId)?.targets ?? [])
    .flatMap((target) => {
      const position = locators.findIndex((entry) => entry.project.id === projectId && entry.target.harness === target.harness);
      const data = position >= 0 ? queries[position]?.data : undefined;
      return isWritableTarget(target) && data && data.family !== "configs"
        && !isObservedProjectInventory(data) && !data.recoveryRequired ? [{ target, inventory: data }] : [];
    });

  const overlayViews = overlay?.kind === "install" || overlay?.kind === "create" ? writableViews(overlay.project.id) : null;
  const observedCopy = observed && overlay?.kind === "observed"
    ? copies(overlay.copy.asset.id, overlay.copy.project.id).filter(isObservedCopy)
      .find(({ target }) => target.harness === overlay.copy.target.harness)
    : undefined;
  // Follow the current inventory after a write or refetch.
  const currentCopy = overlay?.kind === "copy" && !observed
    ? copies(overlay.copy.asset.locator.slug, overlay.copy.project.id)
      .find((entry): entry is ProjectCopy => !isObservedCopy(entry) && entry.target.harness === overlay.copy.target.harness)
    : undefined;
  const importUnavailable = overlay?.kind === "copy" && overlay.action === "import"
    && (!registry?.userImportWritesAvailable || !currentCopy || !canImportCopy(currentCopy));
  const staleOverlay = (overlayViews !== null && (!transfersEnabled || overlayViews.length === 0))
    || (overlay?.kind === "observed" && !observedCopy) || (overlay?.kind === "copy" && observed) || importUnavailable;
  // Close unavailable overlays instead of letting them reappear after a later refetch.
  useEffect(() => {
    if (staleOverlay) setOverlay(null);
  }, [staleOverlay]);

  let overlayNode: ReactNode = null;
  if (observedCopy) {
    overlayNode = (
      <ProjectObservedDetail copy={observedCopy} onClose={close} restoreFocus={restoreFocus} />
    );
  } else if (overlay?.kind === "copy" && registry && !observed && !importUnavailable) {
    const current = currentCopy ?? overlay.copy;
    const key = JSON.stringify([current.asset.locator, projectLocationRevision(current.project), current.project.root]);
    overlayNode = overlay.action === "import" ? (
      <ProjectUserImportDialog key={key} asset={current.asset} inventory={current.inventory} registry={registry}
        sourcePath={`${current.project.root}/${projectDocumentRelativePath(current.asset)}`} onClose={close} restoreFocus={restoreFocus} />
    ) : (
      <ProjectCopyDetail key={key} copy={current} registry={registry} reader={reader} action={overlay.action}
        onClose={close} restoreFocus={restoreFocus} />
    );
  } else if (overlay?.kind === "install" && registry && transfersEnabled) {
    const views = writableViews(overlay.project.id);
    if (views.length) {
      overlayNode = (
        <ProjectInstallSheet key={`${overlay.project.id}:${overlay.slug}`} slug={overlay.slug} project={overlay.project}
          views={views} registry={registry} reader={reader} onClose={close} restoreFocus={restoreFocus} />
      );
    }
  } else if (overlay?.kind === "create" && registry && transfersEnabled && !observed) {
    const views = writableViews(overlay.project.id);
    if (views.length) {
      overlayNode = (
        <ProjectCreateSheet key={overlay.project.id} project={overlay.project} family={family}
          views={views} onClose={close} restoreFocus={restoreFocus} />
      );
    }
  }

  return {
    family,
    registry,
    columns,
    transfersEnabled,
    copies,
    presence: (slug, projectId) => copies(slug, projectId).length,
    projectOnly: (userNames, search, filtersActive) => {
      if (filtersActive) return [];
      const term = search.trim().toLowerCase();
      const found = new Map<string, ProjectOnlyEntry>();
      const matching = new Set<string>();
      for (const { project } of plan) {
        for (const [slug, list] of index.get(project.id) ?? []) {
          if (userNames.has(slug)) continue;
          const description = list.find(({ asset }) => asset.description)?.asset.description ?? undefined;
          const matches = !term || slug.toLowerCase().includes(term)
            || list.some(({ asset }) => asset.relativePath.toLowerCase().includes(term))
            || description?.toLowerCase().includes(term)
            || list.some((entry) => isObservedCopy(entry) && entry.asset.name.toLowerCase().includes(term));
          if (!observed && !matches) continue;
          if (matches) matching.add(slug);
          const entry = found.get(slug) ?? { slug, projects: [] };
          entry.name ??= list.find(isObservedCopy)?.asset.name;
          entry.projects.push(project);
          entry.description ??= description;
          found.set(slug, entry);
        }
      }
      return [...found.values()].filter(({ slug }) => matching.has(slug));
    },
    openCopy,
    openInstall,
    canCreate: (projectId) => transfersEnabled && writableViews(projectId).length > 0,
    canInstall: (projectId) => transfersEnabled && writableViews(projectId).length > 0,
    openCreate,
    notices: notices.length ? <ul className="project-notices" aria-label={copy.notices.label}>{notices}</ul> : null,
    overlay: overlayNode,
  };
}

function ProjectObservedDetail({ copy, onClose, restoreFocus }: {
  copy: ProjectObservedCopy;
  onClose: () => void;
  restoreFocus: () => void;
}) {
  const { project, target, asset } = copy;
  return (
    <ProjectDetailSheet title={asset.name} project={project} target={target} onClose={onClose} restoreFocus={restoreFocus}>
      {asset.description ? <p>{asset.description}</p> : null}
      <dl className="project-facts">
        <div><dt>Project file</dt><dd><code className="project-path">{asset.relativePath}</code></dd></div>
      </dl>
    </ProjectDetailSheet>
  );
}

function projectDocumentRelativePath(asset: ProjectAsset): string {
  return asset.locator.family === "skills" ? `${asset.relativePath}/SKILL.md` : asset.relativePath;
}

function ProjectCopyDetail({ copy, registry, reader, action, onClose, restoreFocus }: {
  copy: ProjectCopy;
  registry: ProjectRegistry;
  reader: ProjectInventoryReader;
  action?: "sync";
  onClose: () => void;
  restoreFocus: () => void;
}) {
  const { project, target, inventory, asset } = copy;
  const text = useProjectsCopy().columns;
  const writable = !inventory.recoveryRequired;
  return (
    <ProjectDetailSheet title={asset.locator.slug} project={project} target={target} onClose={onClose} restoreFocus={restoreFocus}>
      <dl className="project-facts">
        <div><dt>Status</dt><dd>{localStatusLabels[asset.localStatus]}</dd></div>
        <div><dt>Origin</dt><dd>{asset.pin ? <code>{asset.pin.sourceId}</code> : "Unpinned"}</dd></div>
        {asset.pin ? <div><dt>Pinned revision</dt><dd><code>{asset.pin.revision}</code></dd></div> : null}
        {asset.availableRevision ? <div><dt>Available revision</dt><dd><code>{asset.availableRevision}</code></dd></div> : null}
        {asset.reason ? <div><dt>Details</dt><dd>{asset.reason}</dd></div> : null}
      </dl>
      {asset.pin && registry.transferWritesAvailable && writable ? (
        <ProjectPinnedTransfers key={JSON.stringify([asset.pin, asset.resyncAvailable, asset.localStatus])}
          asset={asset} inventory={inventory} registry={registry} readInventory={reader} syncOnOpen={action === "sync"} />
      ) : null}
      {!registry.transferWritesAvailable && writable ? (
        <p className="settings-row__sub">{text.assetReadOnly} <Link to={PROJECT_SETTINGS_PATH}>{text.assetSettings}</Link></p>
      ) : null}
      {canImportCopy(copy) ? registry.userImportWritesAvailable ? (
        <ProjectUserImport asset={asset} inventory={inventory} registry={registry} sourcePath={`${project.root}/${projectDocumentRelativePath(asset)}`} />
      ) : (
        <p className="settings-row__sub">{text.importsOff} <Link to={PROJECT_SETTINGS_PATH}>{text.importSettings}</Link></p>
      ) : null}
      {asset.localStatus !== "missing" && asset.localStatus !== "invalid" && asset.localStatus !== "collision" ? (
        <ProjectDocumentDetail project={project} locator={{ ...asset.locator, scope: inventory.scope }}
          relativePath={projectDocumentRelativePath(asset)}
          editable={registry.transferWritesAvailable === true && writable} />
      ) : <code className="project-path">{asset.relativePath}</code>}
    </ProjectDetailSheet>
  );
}

function ProjectInstallSheet({ slug, project, views, registry, reader, onClose, restoreFocus }: {
  slug: string;
  project: Project;
  views: { target: ProjectTarget; inventory: ProjectAssetsInventory }[];
  registry: ProjectRegistry;
  reader: ProjectInventoryReader;
  onClose: () => void;
  restoreFocus: () => void;
}) {
  const copy = useProjectsCopy();
  const [harness, setHarness] = useState<ProjectHarness>(views[0].target.harness);
  const view = views.find(({ target }) => target.harness === harness) ?? views[0];
  return (
    <ProjectDetailSheet title={copy.install.title(slug)} project={project} target={view.target} onClose={onClose} restoreFocus={restoreFocus}>
      {views.length > 1 ? (
        <label className="project-editor__field">{copy.install.harness}
          <select className="text-input" value={harness} onChange={(event) => setHarness(event.currentTarget.value as ProjectHarness)}>
            {views.map(({ target }) => <option key={target.harness} value={target.harness}>{projectHarnessLabels[target.harness]}</option>)}
          </select>
        </label>
      ) : null}
      <ProjectInstallForm key={view.target.harness} inventory={view.inventory} registry={registry} readInventory={reader}
        sourceSlug={slug} onClose={onClose} />
    </ProjectDetailSheet>
  );
}

function ProjectCreateSheet({ project, family, views, onClose, restoreFocus }: {
  project: Project;
  family: ProjectAssetFamily;
  views: { target: ProjectTarget; inventory: ProjectAssetsInventory }[];
  onClose: () => void;
  restoreFocus: () => void;
}) {
  const copy = useProjectsCopy();
  const [harness, setHarness] = useState<ProjectHarness>(views[0].target.harness);
  const view = views.find(({ target }) => target.harness === harness) ?? views[0];
  return (
    <ProjectDetailSheet title={copy.create.title(family)} project={project} target={view.target} onClose={onClose} restoreFocus={restoreFocus}>
      {views.length > 1 ? (
        <label className="project-editor__field">{copy.install.harness}
          <select className="text-input" value={harness} onChange={(event) => setHarness(event.currentTarget.value as ProjectHarness)}>
            {views.map(({ target }) => <option key={target.harness} value={target.harness}>{projectHarnessLabels[target.harness]}</option>)}
          </select>
        </label>
      ) : null}
      <CreateProjectDocument key={view.target.harness} project={project} target={view.target}
        locator={{ scope: view.inventory.scope, harness: view.target.harness, family }}
        existingSlugs={new Set(view.inventory.items.map(({ locator }) => locator.slug))} onClose={onClose} />
    </ProjectDetailSheet>
  );
}

/* -------------------------------------------------------------------------- */
/* Matrix pieces                                                               */
/* -------------------------------------------------------------------------- */

export function ProjectColumnHeaders({ model, sortKey, direction, onSort }: {
  model: ProjectColumnsModel;
  sortKey: unknown;
  direction: "asc" | "desc";
  onSort: (key: ProjectSortKey) => void;
}) {
  const copy = useProjectsCopy();
  const family = model.family;
  const observed = isObservedProjectFamily(family);
  return model.columns.map(({ project, targets }, position) => {
    const active = isProjectSortKey(sortKey) && sortKey.project === project.id;
    return (
      <th key={project.id} className="matrix-table__th matrix-table__th--project"
        data-first-project={position === 0 ? "true" : undefined}
        aria-sort={active ? (direction === "asc" ? "ascending" : "descending") : "none"}>
        <UiTooltip content={copy.columns.headerTooltip(project.name, project.root)}>
          <button type="button" className="matrix-table__sort-btn matrix-project-header" data-active={active ? "true" : undefined}
            aria-label={copy.columns.sortBy(project.name)} onClick={() => onSort({ project: project.id })}>
            <Folder size={14} aria-hidden="true" className="matrix-project-header__icon" />
            <span className="matrix-project-header__name">{project.name}</span>
            {active ? direction === "asc" ? <ChevronUp size={12} aria-hidden="true" /> : <ChevronDown size={12} aria-hidden="true" /> : null}
          </button>
        </UiTooltip>
        {!observed && !model.transfersEnabled && targets.length > 0 && project.rootStatus === "available" ? (
          <UiTooltip content={copy.columns.assetSettings}>
            <Link className="matrix-project-header__add" to={PROJECT_SETTINGS_PATH}
              aria-label={copy.columns.assetSettingsFor(project.name)}><Settings size={12} aria-hidden="true" /></Link>
          </UiTooltip>
        ) : null}
        {!observed && model.canCreate(project.id) ? (
          <UiTooltip content={copy.create.title(family)}>
            <button type="button" className="matrix-project-header__add" aria-label={copy.create.label(family, project.name)}
              onClick={(event) => model.openCreate(project, event.currentTarget)}>
              <Plus size={12} aria-hidden="true" />
            </button>
          </UiTooltip>
        ) : null}
      </th>
    );
  });
}

export function ProjectColumnCells({ model, slug, name = slug, installable }: {
  model: ProjectColumnsModel;
  slug: string;
  /** Display name when the stable row ID is not a human-readable slug. */
  name?: string;
  /** Whether an empty cell may offer a User → Project install. */
  installable: boolean;
}) {
  return model.columns.map((column, position) => (
    <td key={column.project.id} className="matrix-table__cell matrix-table__cell--project"
      data-first-project={position === 0 ? "true" : undefined}>
      <ProjectCell model={model} column={column} slug={slug} name={name}
        installable={installable && !isObservedProjectFamily(model.family)} />
    </td>
  ));
}

function ProjectCell({ model, column, slug, name, installable }: {
  model: ProjectColumnsModel;
  column: ProjectColumn;
  slug: string;
  name: string;
  installable: boolean;
}) {
  const copy = useProjectsCopy();
  const { project } = column;
  const found = model.copies(slug, project.id);

  if (found.length) {
    return (
      <span className="matrix-project-cell">
        {found.map((entry) => {
          const harnessLabel = projectHarnessLabels[entry.target.harness];
          const observed = isObservedCopy(entry);
          const status = observed ? null : copyStatus(entry.asset);
          const label = copy.columns.openCopy(observed ? entry.asset.name : slug, project.name, harnessLabel)
            + (status ? ` — ${status.label}` : "");
          const syncable = !observed && model.transfersEnabled && !entry.inventory.recoveryRequired && entry.asset.pin
            && !["invalid", "collision"].includes(entry.asset.localStatus);
          return (
            <span className="matrix-project-copy" key={entry.target.harness}>
            <UiTooltip content={status ? `${harnessLabel} — ${status.label}` : harnessLabel}>
              <button type="button" className="matrix-harness-target matrix-harness-target--interactive matrix-harness-target--compact"
                data-state="enabled" data-project-status={status?.tone} aria-label={label}
                onClick={(event) => model.openCopy(entry, event.currentTarget)}>
                <MatrixHarnessIcon label={harnessLabel} harness={entry.target.harness} logoKey={entry.target.harness} />
              </button>
            </UiTooltip>
            {syncable ? <button type="button" className="action-pill matrix-project-sync"
              aria-label={copy.columns.syncFrom(slug, project.name, harnessLabel)}
              onClick={(event) => model.openCopy(entry, event.currentTarget, "sync")}>{copy.columns.sync}</button> : null}
            </span>
          );
        })}
      </span>
    );
  }

  if (column.status === "loading") {
    return <span className="matrix-harness-target" data-state="empty" role="img" aria-label={copy.columns.loading(project.name)}>…</span>;
  }

  if (isObservedProjectFamily(model.family) && (column.status === "unavailable" || column.status === "incomplete")) {
    const unknown = copy.columns.unknownPresence(name, project.name);
    const label = column.reason ? `${unknown}. ${copy.columns.unavailable(project.name, column.reason)}` : unknown;
    return (
      <UiTooltip content={label}>
        <span className="matrix-harness-target" data-state="empty" role="img" aria-label={label}>?</span>
      </UiTooltip>
    );
  }

  // Only a project with a loaded, recovery-free inventory for this family can take an install.
  if (installable && model.canInstall(project.id)) {
    return (
      <UiTooltip content={copy.columns.installTooltip(project.name)}>
        <button type="button" className="action-pill matrix-project-sync"
          aria-label={copy.columns.install(slug, project.name)}
          onClick={(event) => model.openInstall(slug, project, event.currentTarget)}>{copy.columns.installAction}</button>
      </UiTooltip>
    );
  }

  const reason = column.status === "unavailable" ? copy.columns.unavailable(project.name, column.reason ?? "")
    : !column.targets.length ? copy.columns.noHarness(project.name)
      : !installable ? null
        : !model.transfersEnabled ? copy.columns.writesOff
          : copy.columns.unreadable(project.name);
  const label = reason ? `${copy.columns.notInProject(name, project.name)}. ${reason}` : copy.columns.notInProject(name, project.name);
  // Not actionable: plain text with one accessible label. The hover tooltip only repeats
  // the reason visually, so assistive tech is not told twice.
  return (
    <UiTooltip content={reason ?? copy.columns.notInProject(name, project.name)}>
      <span className="matrix-harness-target" data-state="empty" role="img" aria-label={label}>—</span>
    </UiTooltip>
  );
}

export interface ProjectRowSelection {
  selectable: ReadonlySet<string>;
  checked: ReadonlySet<string>;
  toggle: (slug: string) => void;
}

export function matrixSelection(
  userIds: readonly string[], userChecked: ReadonlySet<string>, toggleUser: (id: string) => void,
  projects?: ProjectRowSelection,
) {
  const selectedCount = userIds.filter((id) => userChecked.has(id)).length + (projects?.checked.size ?? 0);
  const totalCount = userIds.length + (projects?.selectable.size ?? 0);
  return {
    selectedCount, totalCount,
    onToggle: () => {
      const select = selectedCount !== totalCount;
      for (const id of userIds) if (userChecked.has(id) !== select) toggleUser(id);
      if (projects) for (const slug of projects.selectable) if (projects.checked.has(slug) !== select) projects.toggle(slug);
    },
  };
}

/** Project rows share the matrix selection controls but never pass refs to User mutations. */
export function ProjectOnlyMatrixRow({ model, entry, harnessCount, selection }: {
  model: ProjectColumnsModel;
  entry: ProjectOnlyEntry;
  harnessCount: number;
  selection?: ProjectRowSelection;
}) {
  const copy = useProjectsCopy();
  const copies = entry.projects.flatMap(({ id }) => model.copies(entry.slug, id));
  const [first] = copies;
  const observed = isObservedProjectFamily(model.family);
  const source = observed ? undefined : copies.find(canImportCopy);
  const name = entry.name ?? entry.slug;
  return (
    <tr className="matrix-table__row matrix-table__row--project-only">
      <td className="matrix-table__cell matrix-table__cell--checkbox">
        {!observed && selection ? <CardSelectCheckbox checked={selection.checked.has(entry.slug)}
          disabled={!selection.selectable.has(entry.slug)} label={`Select project asset ${entry.slug}`}
          onToggle={() => selection.toggle(entry.slug)} /> : null}
      </td>
      <td className="matrix-table__cell matrix-table__cell--identity">
        <div className="matrix-table__name-row">
          {first ? (
            <button type="button" className="project-asset-link matrix-table__name-text"
              onClick={(event) => model.openCopy(first, event.currentTarget)}>{name}</button>
          ) : <span className="matrix-table__name-text">{name}</span>}
          {model.family === "skills" && <span className="matrix-table__tag-pill matrix-table__tag-pill--unlabeled">Unlabeled</span>}
        </div>
        <OverflowTooltipText as="p" className="matrix-table__description">
          {entry.description ?? copy.columns.projectOnlyDescription(entry.projects.map(({ name }) => name))}
        </OverflowTooltipText>
      </td>
      <td className="matrix-table__cell matrix-table__cell--star" />
      {Array.from({ length: harnessCount }, (_, position) => (
        <td key={position} className="matrix-table__cell matrix-table__cell--harness">
          <span className="matrix-harness-target" data-state="empty" aria-hidden="true">—</span>
        </td>
      ))}
      <ProjectColumnCells model={model} slug={entry.slug} name={name} installable={false} />
      <td className="matrix-table__cell matrix-table__cell--compact" />
      <td className="matrix-table__cell matrix-table__cell--coverage">
        {source ? model.registry?.userImportWritesAvailable ? (
          <button type="button" className="action-pill action-pill--accent permission-adopt-btn"
            aria-label={copy.columns.adoptFrom(entry.slug, source.project.name, projectHarnessLabels[source.target.harness])}
            onClick={(event) => model.openCopy(source, event.currentTarget, "import")}>{copy.columns.adopt}</button>
        ) : (
          <Link className="project-notice__action" to={PROJECT_SETTINGS_PATH}>{copy.columns.importSettings}</Link>
        ) : null}
      </td>
    </tr>
  );
}

const PROJECT_COLUMN_WIDTH_PX = 112;
// Checkbox + star + a readable identity column; harness and trailing columns are added per matrix.
const MATRIX_FIXED_WIDTH_PX = 44 + 36 + 260;

/**
 * Once project columns are added, a fixed-layout matrix must scroll horizontally
 * rather than squeeze the identity column to nothing.
 */
export function projectMatrixMinWidth(
  model: ProjectColumnsModel | undefined, harnessCount: number, trailingWidthPx: number,
): string | undefined {
  if (!model?.columns.length) return undefined;
  return `${MATRIX_FIXED_WIDTH_PX + harnessCount * 52 + model.columns.length * PROJECT_COLUMN_WIDTH_PX + trailingWidthPx}px`;
}

export type ArrangedRow<T> =
  | { kind: "user"; entry: T; name: string; slug: string }
  | { kind: "project"; entry: ProjectOnlyEntry; name: string; slug: string };

const compareNames = (left: string, right: string) => left.localeCompare(right, undefined, { sensitivity: "base" });

/**
 * Interleaves User rows (already sorted by the family's own sort) with project-only
 * rows. Name and project sorts order both kinds together; User-only sorts (harness,
 * coverage) keep project-only rows after the User rows.
 */
export function arrangeMatrixRows<T>(
  entries: readonly T[], nameOf: (entry: T) => string, slugOf: (entry: T) => string,
  projectOnly: readonly ProjectOnlyEntry[], sort: { key: unknown; direction: "asc" | "desc" }, model: ProjectColumnsModel,
): ArrangedRow<T>[] {
  const users: ArrangedRow<T>[] = entries.map((entry) => ({ kind: "user", entry, name: nameOf(entry), slug: slugOf(entry) }));
  const projects: ArrangedRow<T>[] = projectOnly.map((entry) => ({ kind: "project", entry, name: entry.name ?? entry.slug, slug: entry.slug }));
  projects.sort((left, right) => compareNames(left.name, right.name) || compareNames(left.slug, right.slug));
  const multiplier = sort.direction === "asc" ? 1 : -1;
  if (sort.key === "name") {
    return [...users, ...projects].sort((left, right) => compareNames(left.name, right.name) * multiplier);
  }
  if (isProjectSortKey(sort.key)) {
    const projectId = sort.key.project;
    return [...users, ...projects].sort((left, right) =>
      (model.presence(right.slug, projectId) - model.presence(left.slug, projectId)) * multiplier
      || compareNames(left.name, right.name));
  }
  return [...users, ...projects];
}
