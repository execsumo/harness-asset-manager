import { Navigate, Route, useLocation, useParams } from "react-router-dom";

import {
  LEGACY_PROJECT_SETTINGS_PATH, LEGACY_PROJECT_WORKSPACE_ROUTE, PROJECT_SETTINGS_ANCHOR, PROJECT_SETTINGS_PATH, projectFamilies,
  projectFamilyFromSegment,
} from "./model";

/** Old project workspace links open the family page, where every project is a column. */
function LegacyProjectRedirect() {
  const { family } = useParams();
  const target = projectFamilyFromSegment(family) ?? "skills";
  return <Navigate to={`/${projectFamilies[target].segment}`} replace />;
}

/** `/settings/projects` (and its `?add=1` deep link) now lives in the Settings page. */
function LegacyProjectSettingsRedirect() {
  const { search } = useLocation();
  const add = new URLSearchParams(search).get("add") === "1";
  return <Navigate to={add ? `/settings?add=1#${PROJECT_SETTINGS_ANCHOR}` : PROJECT_SETTINGS_PATH} replace />;
}

export function getProjectRouteElements() {
  return [
    <Route key="project-settings" path={LEGACY_PROJECT_SETTINGS_PATH} element={<LegacyProjectSettingsRedirect />} />,
    <Route key="project-workspace" path={LEGACY_PROJECT_WORKSPACE_ROUTE} element={<LegacyProjectRedirect />} />,
  ];
}
