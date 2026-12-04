import { lazy, Suspense } from "react";
import { Route } from "react-router-dom";

import RouteLoadingPanel from "../../components/RouteLoadingPanel";
import type { ProjectActions } from "./actions";
import { PROJECT_SETTINGS_PATH, PROJECT_WORKSPACE_ROUTE, type ProjectInventoryReader } from "./model";

const ProjectSettings = lazy(() => import("./ProjectSettings"));
const ProjectWorkspace = lazy(() => import("./ProjectWorkspace"));

export function getProjectRouteElements(readInventory?: ProjectInventoryReader, actions?: ProjectActions) {
  return [
    <Route key="project-settings" path={PROJECT_SETTINGS_PATH} element={
      <Suspense fallback={<RouteLoadingPanel label="Loading projects…" />}><ProjectSettings /></Suspense>
    } />,
    <Route key="project-workspace" path={PROJECT_WORKSPACE_ROUTE} element={
      <Suspense fallback={<RouteLoadingPanel label="Loading project…" />}><ProjectWorkspace readInventory={readInventory} actions={actions} /></Suspense>
    } />,
  ];
}
