import { useId } from "react";
import { Link, useLocation, useMatch, useNavigate } from "react-router-dom";

import { isProjectRemote, PROJECT_REMOTE_MESSAGE, useProjectRegistry } from "./api";
import {
  PROJECT_ADD_PATH, PROJECT_SETTINGS_PATH, PROJECT_WORKSPACE_ROUTE,
  projectFamilies, projectFamilyFromSegment, projectWorkspacePath,
} from "./model";

export function useProjectWorkspaceMatch() {
  return useMatch(PROJECT_WORKSPACE_ROUTE);
}

export function ProjectScopeSwitcher() {
  const match = useProjectWorkspaceMatch();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const registry = useProjectRegistry();
  const statusId = useId();
  const family = match
    ? projectFamilyFromSegment(match.params.family) ?? "skills"
    : projectFamilyFromSegment(pathname.split("/")[1]);
  const projectId = match?.params.projectId;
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
            navigate(id ? projectWorkspacePath(id, family ?? "skills") : family ? `/${projectFamilies[family].segment}` : "/overview");
          }}
        >
          <option value="">User</option>
          {unknownProject ? <option value={projectId} disabled>Project</option> : null}
          {projects?.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select>
      </label>
      {status ? <span id={statusId} className="muted-text" role="status">{status}</span> : null}
      {projects ? <Link className="sidebar-footer-btn" to={PROJECT_ADD_PATH}>Add project</Link> : null}
    </div>
  );
}

export function ManageProjectsLink() {
  return <Link className="action-pill action-pill--md" to={PROJECT_SETTINGS_PATH}>Projects</Link>;
}
