import { lazy, Suspense } from "react";
import { Route } from "react-router-dom";

import RouteLoadingPanel from "../../components/RouteLoadingPanel";
import { LegacyProjectRedirect } from "./navigation";
import { PROJECT_SETTINGS_PATH, PROJECT_WORKSPACE_ROUTE } from "./model";

const ProjectSettings = lazy(() => import("./ProjectSettings"));

export function getProjectRouteElements() {
  return [
    <Route key="project-settings" path={PROJECT_SETTINGS_PATH} element={
      <Suspense fallback={<RouteLoadingPanel label="Loading projects…" />}><ProjectSettings /></Suspense>
    } />,
    <Route key="project-workspace" path={PROJECT_WORKSPACE_ROUTE} element={<LegacyProjectRedirect />} />,
  ];
}
