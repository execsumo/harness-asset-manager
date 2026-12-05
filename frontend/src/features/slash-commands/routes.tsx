import { lazy, Suspense } from "react";
import { Route } from "react-router-dom";

import { AssetRouteRedirect } from "../projects/navigation";
import RouteLoadingPanel from "../../components/RouteLoadingPanel";

const SlashCommandsPage = lazy(() => import("./screens/SlashCommandsPage"));

/** The canonical Slash Commands route declarations, shared by App and routing tests. */
export function getSlashCommandsRouteElements() {
  return [
    <Route
      key="slash-commands"
      path="slash-commands"
      element={
        <Suspense fallback={<RouteLoadingPanel label="Loading slash commands..." />}>
          <SlashCommandsPage />
        </Suspense>
      }
    />,
    <Route key="slash-commands-use" path="slash-commands/use" element={<AssetRouteRedirect to="/slash-commands" />} />,
    <Route
      key="slash-commands-review"
      path="slash-commands/review"
      element={<AssetRouteRedirect to="/slash-commands" status="untracked" />}
    />,
  ];
}
