import { Navigate, Route, useParams } from "react-router-dom";

import {
  LEGACY_PROJECT_SETTINGS_PATH, LEGACY_PROJECT_WORKSPACE_ROUTE, PROJECT_SETTINGS_PATH, projectFamilies,
  projectFamilyFromSegment,
} from "./model";

/** Old project workspace links open the family page, where every project is a column. */
function LegacyProjectRedirect() {
  const { family } = useParams();
  const target = projectFamilyFromSegment(family) ?? "skills";
  return <Navigate to={`/${projectFamilies[target].segment}`} replace />;
}

export function getProjectRouteElements() {
  return [
    <Route key="project-settings" path={LEGACY_PROJECT_SETTINGS_PATH} element={<Navigate to={PROJECT_SETTINGS_PATH} replace />} />,
    <Route key="project-workspace" path={LEGACY_PROJECT_WORKSPACE_ROUTE} element={<LegacyProjectRedirect />} />,
  ];
}
