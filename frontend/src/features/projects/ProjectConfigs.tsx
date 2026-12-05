import { useQueries } from "@tanstack/react-query";
import { Folder } from "lucide-react";
import { useMemo, useRef, useState, type ReactNode } from "react";

import { MatrixHarnessIcon } from "../../components/matrix";
import { UiTooltip } from "../../components/ui/UiTooltip";
import { readProjectInventory, useProjectRegistry } from "./api";
import { useProjectsCopy } from "./i18n";
import { ProjectDetailSheet, ProjectPreferencesDetail } from "./ProjectEditors";
import { ProjectPreferenceCopies } from "./ProjectEffects";
import {
  projectHarnessLabels, projectKeys, projectLocationRevision, readScopedProjectInventory,
  type Project, type ProjectInventory, type ProjectInventoryLocator, type ProjectInventoryReader,
  type ProjectRegistry, type ProjectTarget,
} from "./model";

type PreferencesInventory = Extract<ProjectInventory, { family: "configs" }>;

export interface ProjectConfigRow {
  key: string;
  project: Project;
  target: ProjectTarget;
  inventory?: PreferencesInventory;
  state: "loading" | "error" | "ready";
  retry: () => void;
}

export interface ProjectConfigsModel {
  rows: ProjectConfigRow[];
  open: (row: ProjectConfigRow, trigger: HTMLElement) => void;
  overlay: ReactNode;
}

/**
 * Project preference files (for example `.claude/settings.json`) for every
 * registered, available project, shaped as extra rows for the Configs table.
 */
export function useProjectConfigs(
  { search, filtersActive }: { search: string; filtersActive: boolean },
  reader: ProjectInventoryReader = readProjectInventory,
): ProjectConfigsModel {
  const registryQuery = useProjectRegistry();
  const registry = registryQuery.isSuccess ? registryQuery.data : undefined;
  const entries = useMemo(() => [...(registry?.projects ?? [])]
    .filter(({ rootStatus }) => rootStatus === "available")
    .sort((left, right) => left.name.localeCompare(right.name, undefined, { sensitivity: "base" }))
    .flatMap((project) => (registry?.targets ?? [])
      .filter((target) => target.family === "configs" && project.enabledHarnesses.includes(target.harness))
      .map((target) => ({
        project, target,
        locator: { scope: { kind: "project", projectId: project.id }, harness: target.harness, family: "configs" } as ProjectInventoryLocator,
      }))), [registry]);
  const queries = useQueries({
    queries: entries.map(({ locator }) => ({
      queryKey: projectKeys.inventory(locator),
      queryFn: ({ signal }: { signal: AbortSignal }) => readScopedProjectInventory(reader, locator, signal),
    })),
  });

  const term = search.trim().toLowerCase();
  const rows: ProjectConfigRow[] = filtersActive ? [] : entries.flatMap(({ project, target }, position) => {
    const query = queries[position];
    const label = projectHarnessLabels[target.harness];
    if (term && ![project.name, label, target.pathTemplate, ...target.preferenceKeys]
      .some((value) => value.toLowerCase().includes(term))) return [];
    const inventory = query.data?.family === "configs" ? query.data : undefined;
    return [{
      key: `${project.id}:${target.harness}`, project, target, inventory,
      state: query.isPending ? "loading" : inventory ? "ready" : "error",
      retry: () => void query.refetch(),
    }];
  });

  const [selected, setSelected] = useState<string | null>(null);
  const trigger = useRef<HTMLElement | null>(null);
  const current = selected ? rows.find(({ key }) => key === selected) : undefined;

  return {
    rows,
    open: (row, from) => {
      trigger.current = from;
      setSelected(row.key);
    },
    overlay: current?.inventory && registry ? (
      <ProjectConfigDetail key={JSON.stringify([current.key, projectLocationRevision(current.project), current.project.root])}
        project={current.project} target={current.target} inventory={current.inventory} registry={registry}
        onClose={() => setSelected(null)}
        restoreFocus={() => {
          if (trigger.current?.isConnected) trigger.current.focus();
          trigger.current = null;
        }} />
    ) : null,
  };
}

function ProjectConfigDetail({ project, target, inventory, registry, onClose, restoreFocus }: {
  project: Project;
  target: ProjectTarget;
  inventory: PreferencesInventory;
  registry: ProjectRegistry;
  onClose: () => void;
  restoreFocus: () => void;
}) {
  const writable = registry.preferenceCopyWritesAvailable === true && !inventory.recoveryRequired;
  return (
    <ProjectDetailSheet title={target.pathTemplate} project={project} target={target} onClose={onClose} restoreFocus={restoreFocus}>
      <ProjectPreferencesDetail project={project}
        locator={{ scope: inventory.scope, harness: inventory.harness, family: inventory.family }} target={target} editable={writable} />
      {writable ? <ProjectPreferenceCopies inventory={inventory} target={target} registry={registry} /> : null}
    </ProjectDetailSheet>
  );
}

/** Table rows matching the Configs table's six columns. */
export function ProjectConfigRows({ model }: { model: ProjectConfigsModel }) {
  const copy = useProjectsCopy();
  return model.rows.map((row) => {
    const harnessLabel = projectHarnessLabels[row.target.harness];
    const keyCount = row.inventory ? Object.values(row.inventory.values).filter((value) => value !== undefined && value !== null).length : 0;
    return (
      <tr key={row.key} className="matrix-table__row configs-table__row--project"
        onClick={(event) => {
          if ((event.target as HTMLElement).closest("button, a") || row.state !== "ready") return;
          const button = event.currentTarget.querySelector<HTMLButtonElement>(".configs-table__cell--actions button");
          if (button) model.open(row, button);
        }}>
        <td className="matrix-table__cell matrix-table__cell--identity">
          <div className="configs-table__identity">
            <span className="harness-avatar project-config-avatar" aria-hidden="true">
              <Folder size={18} />
            </span>
            <div className="configs-table__identity-copy">
              <span className="project-config-name">
                <UiTooltip content={`${row.project.name} — ${row.project.root}`}>
                  <span className="matrix-table__name-text">{row.project.name}</span>
                </UiTooltip>
                <span className="project-config-harness" aria-label={harnessLabel} role="img">
                  <MatrixHarnessIcon label={harnessLabel} harness={row.target.harness} logoKey={row.target.harness} />
                </span>
              </span>
              <span className="configs-table__path">{row.target.pathTemplate}</span>
            </div>
          </div>
        </td>
        <td className="matrix-table__cell matrix-table__cell--star" />
        <td className="matrix-table__cell configs-table__cell--status">
          <span className="ui-status-badge ui-status-badge--neutral">{copy.configs.status}</span>
        </td>
        <td className="matrix-table__cell matrix-table__cell--coverage">
          <span className="configs-table__keys" data-empty={keyCount === 0}>
            {row.state === "loading" ? "…" : copy.configs.keys(keyCount)}
          </span>
        </td>
        <td className="matrix-table__cell configs-table__cell--captured">
          <span className="configs-table__captured">—</span>
        </td>
        <td className="matrix-table__cell configs-table__cell--actions">
          {row.state === "error" ? (
            <button type="button" className="action-pill" onClick={row.retry}>{copy.notices.retry}</button>
          ) : (
            <button type="button" className="action-pill" disabled={row.state !== "ready"}
              aria-label={copy.configs.openLabel(row.project.name, harnessLabel)}
              onClick={(event) => model.open(row, event.currentTarget)}>{copy.configs.open}</button>
          )}
        </td>
      </tr>
    );
  });
}
