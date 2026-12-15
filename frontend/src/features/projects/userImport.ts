import { invalidateAgentsQueries } from "../agents/public";
import { invalidateSkillsQueries } from "../skills/public";
import { invalidateSlashCommandQueries } from "../slash-commands/public";
import { previewMatches, sameLocator, userImportRequest } from "./actions";
import { projectEffectWriter } from "./api";
import type { ProjectCopy } from "./ProjectColumns";

export const invalidateUserImportQueries = {
  agents: invalidateAgentsQueries,
  skills: invalidateSkillsQueries,
  slash_commands: invalidateSlashCommandQueries,
};

/** Use a fresh, verified preview for each create-only import, even without a dialog. */
export async function adoptProjectAsset(
  { project, asset, inventory }: ProjectCopy, slug: string, signal: AbortSignal, onApply: () => void,
) {
  const request = userImportRequest(asset, slug);
  const preview = await projectEffectWriter.preview(project.id, request, signal);
  if (preview.operation !== "import_to_user" || !previewMatches(request, preview, inventory)
    || (asset.pin && preview.pin.sourceId !== asset.pin.sourceId) || !preview.token
    || !(Date.parse(preview.expiresAt) > Date.now())) {
    throw new Error("The preview is invalid or expired.");
  }
  signal.throwIfAborted();
  onApply();
  const result = await projectEffectWriter.apply(project.id, { token: preview.token }, request);
  if (!result.affected.some(({ locator, resultingDigest }) => sameLocator(locator, preview.destination)
    && resultingDigest === preview.pin.installedDigest)) {
    throw new Error("HAM could not verify the result. Check the User library before retrying.");
  }
}
