import { useId } from "react";
import { Link, Navigate, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { isProjectRemote, PROJECT_REMOTE_MESSAGE, useProjectRegistry } from "./api";
import { PROJECT_ADD_PATH, PROJECT_SETTINGS_PATH, projectFamilies, projectFamilyFromSegment } from "./model";
import {
  clearAssetSelection, PROJECT_HARNESS_PARAM, PROJECT_PARAM, SCOPE_PARAM,
  useProjectContext,
} from "./workspace";

export function ProjectScopeSwitcher() {
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const registry = useProjectRegistry();
  const statusId = useId();
  const projectId = new URLSearchParams(search).get(PROJECT_PARAM);
  const projects = registry.isError ? undefined : registry.data?.projects;
  const unknownProject = projectId && !projects?.some((project) => project.id === projectId);
  const status = registry.isPending ? "Loading projects…" : registry.isError
    ? isProjectRemote(registry.error) ? PROJECT_REMOTE_MESSAGE : "Could not load projects."
    : null;

  return (
    <div className="project-scope">
      <label className="project-scope__label">
        Workspace
        <select
          className="text-input project-scope__select"
          value={projectId ?? ""}
          aria-describedby={status ? statusId : undefined}
          onChange={(event) => {
            const id = event.currentTarget.value;
            const next = new URLSearchParams(search);
            clearAssetSelection(next, { configs: pathname === "/configs" });
            if (id) next.set(PROJECT_PARAM, id);
            else {
              next.delete(PROJECT_PARAM);
              next.delete(SCOPE_PARAM);
              next.delete(PROJECT_HARNESS_PARAM);
            }
            navigate({ pathname, search: next.toString() });
          }}
        >
          <option value="">User</option>
          {unknownProject ? <option value={projectId} disabled>Project</option> : null}
          {projects?.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select>
      </label>
      {status ? <span id={statusId} className="muted-text" role="status">{status}</span> : null}
      {projects ? <Link className="sidebar-footer-btn" to={withProject(PROJECT_ADD_PATH, projectId)}>Add project</Link> : null}
    </div>
  );
}

export function withProject(to: string, projectId: string | null): string {
  if (!projectId) return to;
  const [pathname, search] = to.split("?");
  const params = new URLSearchParams(search);
  params.set(PROJECT_PARAM, projectId);
  return `${pathname}?${params}`;
}

export function LegacyProjectRedirect() {
  const { projectId, family, harness } = useParams();
  const [params] = useSearchParams();
  const next = new URLSearchParams(params);
  const target = projectFamilyFromSegment(family) ?? "skills";
  clearAssetSelection(next, { configs: target === "configs" });
  if (projectId) next.set(PROJECT_PARAM, projectId);
  if (harness) next.set(PROJECT_HARNESS_PARAM, harness);
  return <Navigate to={{ pathname: `/${projectFamilies[target].segment}`, search: next.toString() }} replace />;
}

export function AssetRouteRedirect({ to, status }: { to: string; status?: string }) {
  const [params] = useSearchParams();
  const next = new URLSearchParams(params);
  if (status) next.set("status", status);
  return <Navigate to={{ pathname: to, search: next.toString() }} replace />;
}

export function ManageProjectsLink() {
  const projectId = useProjectContext();
  return <Link className="action-pill action-pill--md" to={withProject(PROJECT_SETTINGS_PATH, projectId)}>Projects</Link>;
}
