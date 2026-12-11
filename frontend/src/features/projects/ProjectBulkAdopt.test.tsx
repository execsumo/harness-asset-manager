import { fireEvent, screen, within } from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import fixture from "../../../../tests/fixtures/projects/mock-responses.json";
import { errorJson, okJson } from "../../test/fetch";
import { renderWithAppProviders } from "../../test/render";
import type { ProjectUserImportRequest } from "./actions";
import { ProjectBulkActions } from "./ProjectBulkAdopt";
import type { ProjectCopy } from "./ProjectColumns";

const skillsListKey = ["skills", "list"] as const;
const assetSlugs = Array.from({ length: 22 }, (_, index) => `skill-${String(index + 1).padStart(2, "0")}`);

type EffectBody = Pick<ProjectUserImportRequest, "source" | "destination">;
type ApplyBehavior = (body: EffectBody) => Response | undefined;

function openReview(slugs: string[], { apply, previewFailure, sharedSources }: {
  apply?: ApplyBehavior;
  previewFailure?: boolean;
  sharedSources?: boolean;
} = {}) {
  const chosen = slugs.map((slug) => ({
    slug,
    sources: fixture.registry.projects.slice(0, sharedSources ? 2 : 1).map((project): ProjectCopy => {
      const scope = { kind: "project", projectId: project.id } as const;
      const asset: ProjectCopy["asset"] = {
        ...fixture.pinnedInventory.items[0],
        locator: { scope, harness: "claude", family: "skills", slug },
        localStatus: "unmanaged", sourceStatus: "unmapped", pin: null,
      };
      return {
        project: { ...project, enabledHarnesses: ["claude"], rootStatus: "available", locationRevision: 0 },
        target: { harness: "claude", family: "skills", pathTemplate: ".claude/skills/{slug}", preferenceKeys: [], verification: "pending" },
        inventory: { scope, harness: "claude", family: "skills", items: [asset], recoveryRequired: false, issues: [] },
        asset,
      };
    }),
  }));
  const adopted = vi.fn();
  const attempts: EffectBody[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const body = JSON.parse(String(init?.body)) as EffectBody;
    if (path.endsWith("/import-to-user/preview")) {
      if (previewFailure) return errorJson("Source could not be reviewed.", { status: 409 });
      return okJson({ ...fixture.installPreview, operation: "import_to_user", destination: body.destination });
    }
    if (path.endsWith("/import-to-user/apply")) {
      attempts.push(body);
      return apply?.(body) ?? okJson({ affected: [{
        locator: body.destination, resultingDigest: fixture.installPreview.pin.installedDigest,
      }] });
    }
    throw new Error(`Unexpected request: ${path}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  const { queryClient } = renderWithAppProviders(<StrictMode>
    <ProjectBulkActions bulk={{
      chosen, remove: adopted, clear: vi.fn(),
      selection: { selectable: new Set(slugs), checked: new Set(slugs), toggle: vi.fn() },
    }} enabled userCount={0} clearUsers={vi.fn()} />
  </StrictMode>);
  queryClient.setQueryData(skillsListKey, []);
  fireEvent.click(screen.getByRole("button", { name: `Adopt project assets (${slugs.length})` }));
  const dialog = within(screen.getByRole("dialog", { name: "Adopt project assets" }));
  return { dialog, queryClient, attempts, fetchMock, adopted };
}

afterEach(() => vi.unstubAllGlobals());

describe("bulk project adoption review regressions", () => {
  it("ignores submit events from slug editing and exposes an explicit native action", async () => {
    const { dialog, fetchMock, adopted } = openReview(["demo"]);
    const input = dialog.getByRole("textbox", { name: "User slug for demo" });
    const action = dialog.getByRole("button", { name: "Adopt 1 asset" });
    input.focus();
    fireEvent.keyDown(input, { key: "Enter" });
    // jsdom does not perform implicit submission from key events; test the form's default action directly.
    const form = input.closest("form")!;
    expect(action).toHaveAttribute("type", "button");
    expect(form.querySelector('[type="submit"]')).toBeNull();
    expect(fireEvent.submit(form)).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(input).toHaveFocus();

    action.focus();
    expect(action).toHaveFocus();
    fireEvent.click(action);
    expect(await screen.findByText("Adopted 1 asset into your User library.")).toBeVisible();
    expect(adopted).toHaveBeenCalledExactlyOnceWith(["demo"]);
  });

  it("keeps partial failures in the same batch and retains their errors through another successful batch", async () => {
    const { dialog, adopted, attempts } = openReview(assetSlugs, {
      apply: ({ destination }) => destination.slug === "skill-22" ? errorJson("User slug already exists.", { status: 409 }) : undefined,
    });
    const batch = dialog.getByRole("combobox", { name: "Batch" });
    fireEvent.change(batch, { target: { value: "1" } });
    fireEvent.click(dialog.getByRole("button", { name: "Adopt 2 assets" }));
    const failure = await dialog.findByText("User slug already exists.");
    expect(failure).toBeVisible();
    expect(batch).toHaveValue("1");
    expect(adopted).toHaveBeenNthCalledWith(1, ["skill-21"]);
    expect(dialog.getByRole("status")).toHaveFocus();

    fireEvent.change(batch, { target: { value: "0" } });
    fireEvent.click(dialog.getByRole("button", { name: "Adopt 20 assets" }));
    const status = await dialog.findByText("Adopted 20 assets into your User library. 1 remaining.");
    expect(status).toHaveFocus();
    expect(adopted).toHaveBeenNthCalledWith(2, assetSlugs.slice(0, 20));
    expect(dialog.getByText("User slug already exists.")).toBeVisible();
    const input = dialog.getByRole("textbox", { name: "User slug for skill-22" });
    fireEvent.change(input, { target: { value: "renamed" } });
    expect(dialog.queryByText("User slug already exists.")).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: "Adopt 1 asset" }));
    expect(await screen.findByText("Adopted 1 asset into your User library.")).toBeVisible();
    expect(adopted).toHaveBeenNthCalledWith(3, ["skill-22"]);
    expect(attempts.at(-1)?.destination.slug).toBe("renamed");
  });

  it("clears only errors for rows actually changed by a shared source edit", async () => {
    const { dialog } = openReview(["first", "second"], {
      sharedSources: true,
      apply: ({ destination }) => errorJson(`Could not import ${destination.slug}.`, { status: 409 }),
    });
    const secondSource = dialog.getByRole("combobox", { name: "Source for second" });
    fireEvent.change(secondSource, { target: { value: "1" } });
    fireEvent.click(dialog.getByRole("button", { name: "Adopt 2 assets" }));
    expect(await dialog.findByText("Could not import first.")).toBeVisible();
    expect(dialog.getByText("Could not import second.")).toBeVisible();

    fireEvent.change(dialog.getByRole("combobox", { name: "Source for all" }), {
      target: { value: `${fixture.registry.projects[1].id}:claude` },
    });
    expect(dialog.queryByText("Could not import first.")).not.toBeInTheDocument();
    expect(dialog.getByText("Could not import second.")).toBeVisible();
    expect(dialog.getByRole("combobox", { name: "Source for first" })).toHaveValue("1");
  });

  it.each(["lost response", "digest mismatch"])("invalidates the User skills cache after %s without marking the row adopted", async (kind) => {
    const { dialog, queryClient, attempts, adopted } = openReview(["demo"], {
      apply: ({ destination }) => {
        if (kind === "lost response") throw new Error("Connection lost after apply.");
        return okJson({ affected: [{ locator: destination, resultingDigest: "unexpected" }] });
      },
    });
    fireEvent.click(dialog.getByRole("button", { name: "Adopt 1 asset" }));
    const message = kind === "lost response" ? "Connection lost after apply." : /could not verify the result/i;
    expect(await dialog.findByText(message)).toBeVisible();
    expect(queryClient.getQueryState(skillsListKey)?.isInvalidated).toBe(true);
    expect(attempts).toHaveLength(1);
    expect(adopted).not.toHaveBeenCalled();
    expect(dialog.getByRole("status")).toHaveFocus();
  });

  it("does not invalidate the User cache if the preview stops the apply", async () => {
    const { dialog, queryClient, attempts } = openReview(["demo"], { previewFailure: true });
    fireEvent.click(dialog.getByRole("button", { name: "Adopt 1 asset" }));
    expect(await dialog.findByText("Source could not be reviewed.")).toBeVisible();
    expect(attempts).toHaveLength(0);
    expect(queryClient.getQueryState(skillsListKey)?.isInvalidated).toBe(false);
  });

  it("handles constructor as a normal slug, and replaces its error on retry", async () => {
    let attempt = 0;
    const { dialog } = openReview(["constructor"], {
      apply: () => errorJson(`Failure ${++attempt}.`, { status: 409 }),
    });
    const input = dialog.getByRole("textbox", { name: "User slug for constructor" });
    expect(input).not.toHaveAttribute("aria-invalid");
    expect(dialog.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: "Adopt 1 asset" }));
    expect(await dialog.findByText("Failure 1.")).toBeVisible();
    expect(input).toHaveAttribute("aria-invalid", "true");
    fireEvent.click(dialog.getByRole("button", { name: "Adopt 1 remaining" }));
    expect(await dialog.findByText("Failure 2.")).toBeVisible();
    expect(dialog.queryByText("Failure 1.")).not.toBeInTheDocument();
  });
});
