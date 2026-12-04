import { createContext, useCallback, useContext } from "react";
import { useSearchParams } from "react-router-dom";

export const PROJECT_PARAM = "project";
export const SCOPE_PARAM = "scope";
export const PROJECT_ROW_PARAM = "projectAsset";
export const PROJECT_HARNESS_PARAM = "projectHarness";

export type AssetScopeFilter = "all" | "user" | "project";
export const ProjectContext = createContext<string | null>(null);

export function useProjectContext() {
  return useContext(ProjectContext);
}

export function useUserSnapshot() {
  return useProjectContext() !== null;
}

export function clearAssetSelection(params: URLSearchParams, { configs = false } = {}) {
  params.delete(PROJECT_ROW_PARAM);
  params.delete("skill");
  if (configs) params.delete("harness");
}

export function useAssetWorkspace() {
  const [params] = useSearchParams();
  const projectId = params.get(PROJECT_PARAM) || null;
  const requestedScope = params.get(SCOPE_PARAM);
  const scope = !projectId ? "user" : requestedScope === "project" || requestedScope === "user" ? requestedScope : "all";

  return { projectId, scope, showUser: scope !== "project", showProject: scope !== "user" };
}

export function useFamilySearch() {
  const [params, setParams] = useSearchParams();
  const setSearch = useCallback((value: string) => {
    setParams((previous) => {
      const next = new URLSearchParams(previous);
      if (value) next.set("q", value);
      else next.delete("q");
      return next;
    }, { replace: true });
  }, [setParams]);
  return [params.get("q") ?? "", setSearch] as const;
}
