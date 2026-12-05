import { lazy, Suspense } from "react";
import { Route } from "react-router-dom";

import { AssetRouteRedirect } from "../projects/navigation";
import RouteLoadingPanel from "../../components/RouteLoadingPanel";

const SkillsPage = lazy(() => import("./screens/SkillsWorkspacePage"));

/** The canonical Skills route declarations, shared by App and routing tests. */
export function getSkillsRouteElements() {
  return [
    <Route
      key="skills"
      path="skills"
      element={
        <Suspense fallback={<RouteLoadingPanel label="Loading skills..." />}>
          <SkillsPage />
        </Suspense>
      }
    />,
    <Route key="skills-use" path="skills/use" element={<AssetRouteRedirect to="/skills" />} />,
    <Route
      key="skills-review"
      path="skills/review"
      element={<AssetRouteRedirect to="/skills" status="untracked" />}
    />,
    <Route
      key="skills-managed"
      path="skills/managed"
      element={<AssetRouteRedirect to="/skills" />}
    />,
    <Route
      key="skills-unmanaged"
      path="skills/unmanaged"
      element={<AssetRouteRedirect to="/skills" status="untracked" />}
    />,
  ];
}
