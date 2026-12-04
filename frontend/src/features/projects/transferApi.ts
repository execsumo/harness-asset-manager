import type { components } from "../../api/generated";
import { ApiError, authHeaders, fetchJson, WRITE_TIMEOUT_MS } from "../../api/http";
import { apiPath } from "../../api/paths";
import { sameLocator, type ProjectWriter } from "./actions";
import { projectTransferWriter } from "./api";
import { projectSlugPattern } from "./model";

type AssetLocator = components["schemas"]["AssetLocator"];
type AssetCollision = components["schemas"]["AssetCollision"];
const slug = new RegExp(`^${projectSlugPattern}$`);

function resource(projectId: string): string {
  return `/projects/${encodeURIComponent(projectId)}`;
}

export async function readUserTransferSources(
  projectId: string, harness: AssetLocator["harness"], family: AssetLocator["family"], signal: AbortSignal,
): Promise<AssetLocator[]> {
  const result = await fetchJson<AssetLocator[]>(`${resource(projectId)}/user-sources/${harness}/${family}`, { signal });
  if (!Array.isArray(result) || result.some((locator) => locator?.scope?.kind !== "user"
    || locator.harness !== harness || locator.family !== family || typeof locator.slug !== "string" || !slug.test(locator.slug))
    || new Set(result.map(({ slug }) => slug)).size !== result.length) {
    throw new Error("The User source list did not match the selected harness and family.");
  }
  return result;
}

export class ProjectTransferCollision extends Error {
  constructor(readonly details: AssetCollision) {
    super(details.error);
  }
}

// The shared JSON client reduces HTTP errors to a message and code. This
// transfer preview also consumes the structured, non-applicable 409 body.
export const transferReviewWriter: ProjectWriter = {
  ...projectTransferWriter,
  async preview(projectId, request, signal) {
    if ((request.operation === "copy_preferences" || request.operation === "import_to_user")
      || request.destination.scope.kind !== "project" || request.destination.scope.projectId !== projectId) {
      throw new Error("This transfer requires a destination in the current project.");
    }
    const timeout = AbortSignal.timeout(WRITE_TIMEOUT_MS);
    try {
      const response = await fetch(apiPath(`${resource(projectId)}/preview`), {
        method: "POST", body: JSON.stringify(request),
        headers: authHeaders({ "Content-Type": "application/json" }),
        signal: AbortSignal.any([signal, timeout]),
      });
      const payload = await response.json().catch(() => null) as components["schemas"]["AssetPreview"] | Partial<AssetCollision> | null;
      signal.throwIfAborted();
      timeout.throwIfAborted();
      if (response.ok) {
        if (!payload) throw new Error("The server did not return a preview.");
        return payload as components["schemas"]["AssetPreview"];
      }
      if (payload && typeof payload === "object" && "error" in payload && typeof payload.error === "string") {
        const { destination, destinationPath, diff, fileChanges, code } = payload;
        if (response.status === 409 && code === "collision" && destination?.scope?.kind === "project"
          && sameLocator(request.destination, destination) && typeof destinationPath === "string"
          && typeof diff === "string" && Array.isArray(fileChanges) && !("token" in payload)) {
          throw new ProjectTransferCollision({ code, error: payload.error, destination, destinationPath, diff, fileChanges });
        }
        throw new ApiError(payload.error, code ?? "request_failed", response.status);
      }
      throw new ApiError(`${response.status} ${response.statusText}`, "request_failed", response.status);
    } catch (error) {
      if (timeout.aborted && !signal.aborted) {
        throw new Error("The server did not respond in time. Check that harness-asset-manager is still running.", { cause: error });
      }
      if (error instanceof TypeError && !signal.aborted) {
        throw new Error("Could not reach the server. Check that harness-asset-manager is still running.", { cause: error });
      }
      throw error;
    }
  },
};
