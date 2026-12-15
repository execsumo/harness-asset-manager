import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import fixture from "../../../../tests/fixtures/projects/mock-responses.json";
import { errorJson, okJson } from "../../test/fetch";
import { renderWithAppProviders } from "../../test/render";
import { MatrixView } from "../skills/components/matrix/MatrixView";
import type { HarnessColumn, SkillListRow } from "../skills/model/types";
import type { ProjectActionPreview } from "./actions";
import type { ProjectInventory, ProjectRegistry } from "./model";
import { ProjectBulkActions, ProjectConfigRows, skillProjectSlug, useProjectBulkSelection, useProjectConfigs, useProjectColumns } from "./public";

const registry = fixture.registry as ProjectRegistry;
const [projectA, projectB] = registry.projects;
const inventoryA = fixture.pinnedInventory as ProjectInventory;
const inventoryB = fixture.changedInventory as ProjectInventory;
const changedAsset = fixture.changedInventory.items[0];
const preferencesPreview = fixture.preferencePreview as ProjectActionPreview;
const selectionToken = "00000000-0000-4000-8000-00000000000d";
const resourceB = `/api/projects/${projectB.id}`;
const inventoryPath = (projectId: string, harness = "claude", family = "skills") =>
  `/api/projects/${projectId}/inventory/${harness}/${family}`;

type FetchHandler = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
/** Returns a response for the requests a test cares about, or undefined to fall through to the defaults. */
type RouteHandler = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response | undefined>;

const harnessColumns: HarnessColumn[] = [{ harness: "claude", label: "Claude", logoKey: "claude", installed: true }];

function userRow(name: string): SkillListRow {
  return {
    skillRef: `shared:${name}`,
    name,
    description: `${name} description`,
    displayStatus: "Managed",
    tags: [],
    agents: [],
    actions: { canManage: false, canStopManaging: true, canDelete: true },
    conformance: [],
    cells: [{ harness: "claude", label: "Claude", logoKey: "claude", state: "enabled", interactive: true }],
  };
}

function emptyInventory(projectId: string, harness: string, family = "skills") {
  return { scope: { kind: "project", projectId }, harness, family, items: [], recoveryRequired: false, issues: [] };
}

function SkillsWithProjects({ rows, search = "", filtersActive = false, onToggleChecked }: {
  rows: SkillListRow[];
  search?: string;
  filtersActive?: boolean;
  onToggleChecked: (ref: string) => void;
}) {
  const model = useProjectColumns("skills");
  const projectOnly = model.projectOnly(new Set(rows.map(skillProjectSlug)), search, filtersActive);
  const bulk = useProjectBulkSelection(model, projectOnly);
  const [checked, setChecked] = useState<ReadonlySet<string>>(() => new Set());
  return (
    <>
      {model.notices}
      <MatrixView
        projectColumns={model}
        projectOnly={projectOnly}
        projectSelection={bulk.selection}
        rows={rows}
        harnessColumns={harnessColumns}
        checkedRefs={checked}
        selectedSkillRef={null}
        pendingToggleKeys={new Set()}
        onOpenSkill={vi.fn()}
        onToggleChecked={(ref) => {
          onToggleChecked(ref);
          setChecked((current) => {
            const next = new Set(current);
            if (!next.delete(ref)) next.add(ref);
            return next;
          });
        }}
        onToggleCell={vi.fn()}
      />
      <ProjectBulkActions bulk={bulk} enabled={model.registry?.userImportWritesAvailable === true}
        userCount={checked.size} clearUsers={() => setChecked(new Set())} />
      {model.overlay}
    </>
  );
}

function renderSkills({ rows = [userRow("demo")], projects = registry, search, filtersActive, handle }: {
  rows?: SkillListRow[];
  projects?: Partial<ProjectRegistry>;
  search?: string;
  filtersActive?: boolean;
  handle?: RouteHandler;
} = {}) {
  const fetchMock = vi.fn<FetchHandler>(async (input, init) => {
    const path = String(input);
    const response = handle ? await handle(input, init) : undefined;
    if (response) return response;
    if (path === "/api/projects") return okJson({ ...registry, ...projects });
    if (path === inventoryPath(projectA.id)) return okJson(inventoryA);
    if (path === inventoryPath(projectB.id)) return okJson(inventoryB);
    const codex = /^\/api\/projects\/([^/]+)\/inventory\/codex\/skills$/.exec(path);
    if (codex) return okJson(emptyInventory(codex[1], "codex"));
    const asset = [...fixture.pinnedInventory.items, ...fixture.changedInventory.items]
      .find(({ locator }) => path === `/api/projects/${locator.scope.projectId}/edit/${locator.harness}/${locator.family}/${locator.slug}`);
    if (asset && (init?.method ?? "GET") === "GET") {
      return okJson({ ...asset, relativePath: `${asset.relativePath}/SKILL.md`, content: "# Project skill", digest: asset.pin.installedDigest });
    }
    throw new Error(`Unexpected request ${path}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  const onToggleChecked = vi.fn();
  const result = renderWithAppProviders(
    <SkillsWithProjects rows={rows} search={search} filtersActive={filtersActive} onToggleChecked={onToggleChecked} />,
  );
  return { ...result, fetchMock, onToggleChecked };
}

function bodyRows() {
  return within(screen.getByRole("table", { name: "Skills harness matrix" })).getAllByRole("row").slice(1);
}

function previewChange(dialog: ReturnType<typeof within>) {
  fireEvent.click(dialog.getByRole("button", { name: "Preview change" }));
}

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  });
});

afterEach(() => vi.unstubAllGlobals());

describe("project columns in a family matrix", () => {
  it("adds one sortable column per project, ordered by name, between the harnesses and Active", async () => {
    renderSkills({ projects: { projects: [projectB, projectA] } });
    const header = await screen.findByRole("button", { name: "Sort by Project A" });
    const names = within(screen.getByRole("table")).getAllByRole("columnheader")
      .map((cell) => cell.getAttribute("aria-label") ?? cell.textContent);
    expect(names).toEqual(["", "Skill", "", "", "Project A", "Project B", "Harnesses", "Active"]);
    expect(header.closest("th")).toHaveAttribute("data-first-project", "true");
    expect(screen.getByRole("button", { name: "Sort by Project B" }).closest("th")).not.toHaveAttribute("data-first-project");
    fireEvent.focus(header);
    expect(await screen.findByRole("tooltip")).toHaveTextContent("Project A — /example/project-a");
  });

  it("merges a User asset with its project copies by slug and flags non-clean copies", async () => {
    renderSkills();
    const pinned = await screen.findByRole("button", { name: "Open demo in Project A (Claude Code)" });
    const modified = screen.getByRole("button", { name: "Open demo in Project B (Claude Code) — Locally modified" });
    expect(pinned).not.toHaveAttribute("data-project-status");
    expect(modified).toHaveAttribute("data-project-status", "warning");
    expect(bodyRows()).toHaveLength(1);
  });

  it("matches a Skill by its folder slug, not its display name", async () => {
    renderSkills({ rows: [{ ...userRow("Demo Skill"), slug: "demo" }] });
    const copyA = await screen.findByRole("button", { name: "Open demo in Project A (Claude Code)" });
    expect(copyA.closest("tr")).toHaveTextContent("Demo Skill");
    expect(bodyRows()).toHaveLength(1);
  });

  it("shows one logo per harness root that holds the same slug", async () => {
    renderSkills({
      handle: async (input) => String(input) === inventoryPath(projectA.id, "codex") ? okJson({
        ...emptyInventory(projectA.id, "codex"),
        items: [{
          locator: { scope: { kind: "project", projectId: projectA.id }, harness: "codex", family: "skills", slug: "demo" },
          relativePath: ".agents/skills/demo", pin: null, localStatus: "collision", sourceStatus: "unmapped",
        }],
      }) : undefined,
    });
    const cell = (await screen.findByRole("button", { name: "Open demo in Project A (Claude Code)" })).closest("td") as HTMLElement;
    const copies = within(cell).getAllByRole("button");
    expect(copies.map((button) => button.getAttribute("aria-label"))).toEqual([
      "Open demo in Project A (Claude Code)",
      "Open demo in Project A (Codex CLI) — Collision",
    ]);
    expect(copies[1]).toHaveAttribute("data-project-status", "danger");
  });

  it("selects and deselects both visible User and project skills", async () => {
    const { onToggleChecked } = renderSkills({ rows: [userRow("alpha")] });
    const projectOnly = (await screen.findByRole("button", { name: "demo" })).closest("tr") as HTMLElement;
    expect(within(projectOnly).getByText("demo")).toBeVisible();
    expect(within(projectOnly).getByText("In Project A, Project B")).toBeVisible();
    expect(within(within(projectOnly).getAllByRole("cell").at(-1)!).getByRole("link", { name: "Import settings" }))
      .toHaveAttribute("href", "/settings#projects");
    const checkbox = within(projectOnly).getByRole("checkbox", { name: "Select project asset demo" });
    expect(checkbox).not.toBeChecked();
    expect(within(projectOnly).queryByRole("button", { name: /^Star/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox", { name: "Select all visible skills" }));
    expect(onToggleChecked).toHaveBeenCalledExactlyOnceWith("shared:alpha");
    expect(checkbox).toBeChecked();
    expect(screen.getByRole("link", { name: "Turn on Imports to User" })).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Deselect project rows" }));
    expect(checkbox).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Deselect alpha" })).toBeChecked();
    expect(within(projectOnly).getByRole("button", { name: "Open demo in Project A (Claude Code)" })).toBeVisible();
    fireEvent.click(within(projectOnly).getByRole("button", { name: "demo" }));
    expect(await screen.findByRole("dialog", { name: "demo · Project" })).toBeVisible();
  });

  it("subtitles a project-only row with its frontmatter description when one exists", async () => {
    renderSkills({
      rows: [userRow("alpha")],
      handle: async (input) => String(input) === inventoryPath(projectB.id) ? okJson({
        ...inventoryB, items: [{ ...changedAsset, description: "Reviews diffs before merge" }],
      }) : undefined,
    });
    const row = (await screen.findByRole("button", { name: "demo" })).closest("tr") as HTMLElement;
    expect(await within(row).findByText("Reviews diffs before merge")).toBeVisible();
    expect(within(row).queryByText(/^In Project/)).not.toBeInTheDocument();
  });

  it("filters project-only rows by search and hides them under User-only filters", async () => {
    const { unmount } = renderSkills({ rows: [userRow("alpha")], search: "zzz" });
    expect(await screen.findByRole("button", { name: "Sort by Project A" })).toBeVisible();
    await waitFor(() => expect(screen.getAllByRole("img", { name: /^alpha is not in Project/ })).toHaveLength(2));
    expect(bodyRows()).toHaveLength(1);
    unmount();

    const filtered = renderSkills({ rows: [userRow("alpha")], filtersActive: true });
    await waitFor(() => expect(screen.getAllByRole("img", { name: /^alpha is not in Project/ })).toHaveLength(2));
    expect(bodyRows()).toHaveLength(1);
    filtered.unmount();

    renderSkills({ rows: [userRow("alpha")], search: "DEM" });
    expect(await screen.findByRole("button", { name: "demo" })).toBeVisible();
  });

  it("renders non-actionable empty cells as plain text with one label while project writes are off", async () => {
    const { fetchMock } = renderSkills({ rows: [userRow("alpha")] });
    const cell = await screen.findByRole("img", {
      name: "alpha is not in Project A. Allow project asset changes in Settings to install here.",
    });
    expect(cell.tagName).toBe("SPAN");
    expect(cell).not.toHaveAttribute("tabindex");
    expect(cell).toHaveTextContent("—");
    expect(cell).toHaveAttribute("data-state", "empty");
    // The same em-dash element and class as an empty User harness cell.
    expect(cell).toHaveClass("matrix-harness-target");
    expect(screen.queryByRole("button", { name: /^alpha is not in/ })).not.toBeInTheDocument();
    fireEvent.click(cell);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.every(([, init]) => (init?.method ?? "GET") === "GET")).toBe(true);
  });

  it("opens a project copy read-only while transfers are off", async () => {
    renderSkills();
    fireEvent.click(await screen.findByRole("button", { name: "Open demo in Project B (Claude Code) — Locally modified" }));
    const dialog = within(await screen.findByRole("dialog", { name: "demo · Project" }));
    expect(dialog.getByText("Locally modified")).toBeVisible();
    expect(await dialog.findByText("Project file:")).toBeVisible();
    for (const name of ["Sync from source", "Reconnect source", "Import to User"]) {
      expect(dialog.queryByRole("button", { name })).not.toBeInTheDocument();
    }
  });

  it("renders a stable matrix with no project columns when nothing is registered", async () => {
    const { fetchMock } = renderSkills({ projects: { projects: [] } });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/projects", expect.anything()));
    expect(within(screen.getByRole("table")).getAllByRole("columnheader")).toHaveLength(6);
    expect(screen.queryByRole("list", { name: "Project notices" })).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual(["/api/projects"]);
  });

  it("keeps a column for a project with zero assets", async () => {
    renderSkills({
      projects: { projects: [{ ...projectA, name: "Empty checkout" }] },
      handle: async (input) => String(input) === inventoryPath(projectA.id) ? okJson(emptyInventory(projectA.id, "claude")) : undefined,
    });
    expect(await screen.findByRole("button", { name: "Sort by Empty checkout" })).toBeVisible();
    expect(await screen.findByRole("img", { name: /^demo is not in Empty checkout/ })).toBeVisible();
    expect(bodyRows()).toHaveLength(1);
  });

  it("sorts by presence in a project column, then by name", async () => {
    renderSkills({ rows: [userRow("alpha"), userRow("zeta")] });
    await screen.findByRole("button", { name: "demo" });
    const names = () => bodyRows().map((row) => within(row).getAllByText(/^(alpha|demo|zeta)$/)[0].textContent);
    expect(names()).toEqual(["alpha", "demo", "zeta"]);
    fireEvent.click(screen.getByRole("button", { name: "Sort by Project A" }));
    expect(names()).toEqual(["demo", "alpha", "zeta"]);
    expect(screen.getByRole("button", { name: "Sort by Project A" }).closest("th")).toHaveAttribute("aria-sort", "ascending");
    fireEvent.click(screen.getByRole("button", { name: "Sort by Project A" }));
    expect(names()).toEqual(["alpha", "zeta", "demo"]);
  });

  it("explains unavailable checkouts and failed reads without hiding the User rows", async () => {
    const { fetchMock } = renderSkills({
      projects: { projects: [{ ...projectA, rootStatus: "missing" }, projectB] },
      handle: async (input) => String(input) === inventoryPath(projectB.id) ? errorJson("boom") : undefined,
    });
    const notices = within(await screen.findByRole("list", { name: "Project notices" }));
    expect(await notices.findByText("Project B · Claude Code: could not load project assets.")).toBeVisible();
    expect(notices.getByText("Project A: Checkout missing.")).toBeVisible();
    expect(notices.getByRole("link", { name: "Open Settings → Projects" })).toHaveAttribute("href", "/settings#projects");
    expect(screen.getByRole("img", { name: /^demo is not in Project A\. Project A: Checkout missing/ })).toBeVisible();
    expect(fetchMock.mock.calls.some(([path]) => path === inventoryPath(projectA.id))).toBe(false);
    fireEvent.click(notices.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(fetchMock.mock.calls.filter(([path]) => path === inventoryPath(projectB.id))).toHaveLength(2));
  });
});

describe("project column writes", () => {
  const transferRegistry = { transferWritesAvailable: true };

  it("does not offer an install when no inventory of the project is usable", async () => {
    renderSkills({
      rows: [userRow("alpha")],
      projects: { ...transferRegistry, projects: [projectA, projectB] },
      handle: async (input) => {
        const path = String(input);
        if (path === inventoryPath(projectA.id)) return okJson({ ...inventoryA, recoveryRequired: true });
        if (path === inventoryPath(projectA.id, "codex")) return okJson({ ...emptyInventory(projectA.id, "codex"), recoveryRequired: true });
        if (path === inventoryPath(projectB.id) || path === inventoryPath(projectB.id, "codex")) return errorJson("boom");
        return undefined;
      },
    });
    const cellA = await screen.findByRole("img", { name: /^alpha is not in Project A\. Project A can't take installs/ });
    expect(await screen.findByRole("img", { name: /^alpha is not in Project B\. Project B can't take installs/ })).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Install alpha/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^New skill in/ })).not.toBeInTheDocument();
    fireEvent.click(cellA);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("closes an open install sheet when the project's inventory stops being usable", async () => {
    let recovery = false;
    const { queryClient } = renderSkills({
      rows: [userRow("alpha")],
      projects: { ...transferRegistry, projects: [projectB] },
      handle: async (input) => {
        const path = String(input);
        if (path === inventoryPath(projectB.id)) return okJson({ ...inventoryB, recoveryRequired: recovery });
        if (path === inventoryPath(projectB.id, "codex")) return okJson({ ...emptyInventory(projectB.id, "codex"), recoveryRequired: recovery });
        if (path === `${resourceB}/user-sources/claude/skills`) return okJson([]);
        return undefined;
      },
    });
    fireEvent.click(await screen.findByRole("button", { name: "Install alpha into Project B" }));
    expect(await screen.findByRole("dialog", { name: "Install alpha · Project" })).toBeVisible();
    recovery = true;
    await act(async () => { await queryClient.invalidateQueries(); });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    recovery = false;
    await act(async () => { await queryClient.invalidateQueries(); });
    expect(await screen.findByRole("button", { name: "Install alpha into Project B" })).toBeVisible();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("offers a + in each project header only while transfers are on", async () => {
    const { unmount } = renderSkills();
    expect(await screen.findByRole("button", { name: "Open demo in Project A (Claude Code)" })).toBeVisible();
    expect(screen.queryByRole("button", { name: /^New skill in/ })).not.toBeInTheDocument();
    unmount();

    renderSkills({ projects: transferRegistry });
    expect(await screen.findByRole("button", { name: "New skill in Project A" })).toBeVisible();
    expect(screen.getByRole("button", { name: "New skill in Project B" }).closest("th")).toHaveClass("matrix-table__th--project");
  });

  it("creates a new asset directly in a project from its column header", async () => {
    const createPath = `/api/projects/${projectA.id}/edit/claude/skills/new-demo`;
    const write = vi.fn();
    renderSkills({
      projects: { ...transferRegistry, projects: [{ ...projectA, locationRevision: 8 }, projectB] },
      handle: async (input, init) => {
        if (String(input) !== createPath) return undefined;
        write(init?.method, JSON.parse(String(init?.body)));
        return errorJson("The checkout moved.", { status: 409 });
      },
    });
    fireEvent.click(await screen.findByRole("button", { name: "New skill in Project A" }));
    const sheet = within(await screen.findByRole("dialog", { name: "New Project skill · Project" }));
    expect(sheet.getByRole("combobox", { name: "Destination harness" })).toHaveValue("claude");
    fireEvent.change(sheet.getByRole("textbox", { name: "Slug" }), { target: { value: "demo" } });
    expect(sheet.getByText("This slug already has a Project row for the selected harness.")).toBeVisible();
    fireEvent.change(sheet.getByRole("textbox", { name: "Slug" }), { target: { value: "new-demo" } });
    fireEvent.click(sheet.getByRole("button", { name: "Edit skills source" }));
    const content = "Required skill content";
    fireEvent.change(sheet.getByRole("textbox", { name: "Source" }), { target: { value: content } });
    fireEvent.click(sheet.getByRole("button", { name: "Review Project creation" }));
    const confirm = within(screen.getByRole("dialog", { name: "Create Project file?" }));
    expect(confirm.getByText("/example/project-a/.claude/skills/new-demo/SKILL.md")).toBeVisible();
    expect(write).not.toHaveBeenCalled();
    fireEvent.click(confirm.getByRole("button", { name: "Create in Project" }));
    expect(await confirm.findByRole("alert")).toHaveTextContent("Open a fresh review for this destination.");
    expect(write).toHaveBeenCalledExactlyOnceWith("PUT", { content, expectedDigest: null, expectedLocationRevision: 8 });
  });

  it("installs a User asset into a project from its empty cell, after capture and review", async () => {
    const source = { scope: { kind: "user" }, harness: "claude", family: "skills", slug: "demo-copy" };
    const writes = vi.fn<FetchHandler>(async (input) => {
      const path = String(input);
      if (path === `${resourceB}/capture`) return okJson({
        sourceId: fixture.installPreview.pin.sourceId, revision: fixture.installPreview.pin.revision, selectionToken,
      });
      if (path === `${resourceB}/preview`) return okJson(fixture.installPreview);
      if (path === `${resourceB}/apply`) return okJson({
        affected: [{ locator: fixture.installPreview.destination, resultingDigest: fixture.installPreview.pin.installedDigest }],
      });
      throw new Error(`Unexpected request ${path}`);
    });
    renderSkills({
      rows: [userRow("demo-copy")],
      projects: transferRegistry,
      handle: async (input, init) => {
        const path = String(input);
        if (path === `${resourceB}/user-sources/claude/skills`) return okJson(["demo", "demo-copy"].map((slug) => ({ ...source, slug })));
        if (path.endsWith("/capture") || path.endsWith("/preview") || path.endsWith("/apply")) return writes(input, init);
        return undefined;
      },
    });
    fireEvent.click(await screen.findByRole("button", { name: "Install demo-copy into Project B" }));
    const sheet = within(await screen.findByRole("dialog", { name: "Install demo-copy · Project" }));
    expect(sheet.getByRole("combobox", { name: "Destination harness" })).toHaveValue("claude");
    const form = within(sheet.getByRole("form", { name: "Install project asset" }));
    expect(form.getByRole("combobox", { name: "Source location" })).toHaveValue("user");
    expect(await form.findByRole("combobox", { name: "Source asset" })).toHaveValue("demo-copy");
    expect(form.getByRole("textbox", { name: "Destination slug" })).toHaveValue("demo-copy");
    expect(writes).not.toHaveBeenCalled();
    fireEvent.click(form.getByRole("button", { name: "Review install" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Install" }));
    expect(dialog.getByText("User canonical store / Claude Code / demo-copy")).toBeVisible();
    expect(await dialog.findByText(fixture.installPreview.destinationPath)).toBeVisible();
    fireEvent.click(dialog.getByRole("button", { name: "Apply change" }));
    expect(await screen.findByText("Project change applied.")).toBeVisible();
    expect(writes.mock.calls.map(([path, init]) => [path, init?.method, JSON.parse(String(init?.body))])).toEqual([
      [`${resourceB}/capture`, "POST", { source, saveAsOrigin: false }],
      [`${resourceB}/preview`, "POST", { ...fixture.installPreviewRequest, source, selectionToken, linkExisting: false }],
      [`${resourceB}/apply`, "POST", { token: fixture.installPreview.token }],
    ]);
  });

  it("does not offer installs from a project-only row", async () => {
    renderSkills({ rows: [], projects: { ...transferRegistry, projects: [projectA, projectB] },
      handle: async (input) => String(input) === inventoryPath(projectB.id) ? okJson(emptyInventory(projectB.id, "claude")) : undefined });
    expect(await screen.findByRole("button", { name: "demo" })).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Install/ })).not.toBeInTheDocument();
    expect(screen.getByRole("img", { name: "demo is not in Project B" })).toBeVisible();
  });

  it("checks for updates on a pinned copy and applies only after reviewing local changes", async () => {
    const { locator, pin, availableRevision } = changedAsset;
    const writes = vi.fn<FetchHandler>(async (input) => {
      const path = String(input);
      if (path === `${resourceB}/check-updates`) return okJson({
        target: locator, sourceStatus: "update_available", localStatus: "modified", availableRevision, selectionToken,
      });
      if (path === `${resourceB}/preview`) return okJson({
        ...fixture.installPreview, operation: "update", effect: "replace", destination: locator,
        pin: { ...pin, revision: availableRevision },
        localChanges: [{ path: ".claude/skills/demo/local.txt", before: null, after: { digest: pin.installedDigest, size: 10, executable: false } }],
      });
      if (path === `${resourceB}/apply`) return okJson({ affected: [{ locator, resultingDigest: pin.installedDigest }] });
      throw new Error(`Unexpected request ${path}`);
    });
    renderSkills({
      projects: transferRegistry,
      handle: async (input, init) => init?.method === "POST" ? writes(input, init) : undefined,
    });
    fireEvent.click(await screen.findByRole("button", { name: "Sync demo in Project B (Claude Code) from source" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Sync from source" }));
    const local = within(await dialog.findByRole("region", { name: "Local changes since the pin" }));
    expect(local.getByText(".claude/skills/demo/local.txt")).toBeVisible();
    const apply = dialog.getByRole("button", { name: "Apply change" });
    expect(apply).toBeDisabled();
    fireEvent.click(dialog.getByRole("checkbox", { name: "Replace the current files at this destination" }));
    fireEvent.click(apply);
    expect(await screen.findByText("Project change applied.")).toBeVisible();
    expect(writes.mock.calls.map(([path, init]) => [path, JSON.parse(String(init?.body))])).toEqual([
      [`${resourceB}/check-updates`, { target: locator }],
      [`${resourceB}/preview`, { operation: "update", destination: locator, source: null, revision: availableRevision, selectionToken, linkExisting: false }],
      [`${resourceB}/apply`, { token: fixture.installPreview.token, confirmReplacement: true }],
    ]);
  });

  it("adopts in a single confirmation and requires a new explicit confirmation when bulk approvals become stale", async () => {
    const demo = fixture.pinnedInventory.items[0];
    const second = { ...demo, locator: { ...demo.locator, slug: "second" }, relativePath: ".claude/skills/second" };
    const alternative = { ...demo, locator: { ...demo.locator, scope: { kind: "project", projectId: projectB.id } } };
    const third = { ...second, locator: { ...second.locator, slug: "third" }, relativePath: ".claude/skills/third" };
    const token = fixture.installPreview.token;
    let sawStale = false;
    const writes = vi.fn<FetchHandler>(async (input, init) => {
      const path = String(input);
      const { source, destination, token: applyToken } = JSON.parse(String(init?.body));
      if (path.endsWith("/preview") && source.slug === "second") return errorJson("Destination already occupied", { status: 409 });
      const renewing = source.slug === "third" && sawStale;
      if (path.endsWith("/preview")) return okJson({ ...fixture.installPreview,
        token: renewing ? "renewed-token" : token,
        operation: "import_to_user", effect: "create", destination, destinationPath: `/example/user/skills/${destination.slug}`,
        pin: demo.pin });
      if (source.slug === "third" && applyToken === token) {
        sawStale = true;
        return okJson({ error: "Shared parent changed", code: "stale_preview" }, { ok: false, status: 409 });
      }
      if (path.endsWith("/apply")) return okJson({ affected: [{ locator: destination, resultingDigest: demo.pin.installedDigest }] });
      throw new Error(`Unexpected request ${path}`);
    });
    renderSkills({ rows: [userRow("alpha")], projects: { userImportWritesAvailable: true }, handle: async (input, init) => {
      if (init?.method === "POST") return writes(input, init);
      if (String(input) === inventoryPath(projectA.id)) return okJson({ ...inventoryA, items: [demo, second, third] });
      if (String(input) === inventoryPath(projectB.id)) return okJson({ ...inventoryB, items: [alternative] });
    } });
    const checkbox = await screen.findByRole("checkbox", { name: "Select project asset demo" });
    fireEvent.keyDown(checkbox, { key: " " });
    expect(checkbox).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Select all visible skills" })).not.toBeChecked();
    fireEvent.click(screen.getByRole("checkbox", { name: "Select project asset second" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select project asset third" }));
    fireEvent.click(screen.getByRole("button", { name: "Review project adoption (3)" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Adopt project assets" }));
    // Only demo has multiple sources; single-source items do not render a redundant source select.
    expect(dialog.getByRole("combobox", { name: "Source for demo" })).toBeVisible();
    expect(dialog.queryByRole("combobox", { name: "Source for second" })).not.toBeInTheDocument();
    expect(dialog.queryByRole("combobox", { name: "Source for third" })).not.toBeInTheDocument();
    fireEvent.change(dialog.getByRole("combobox", { name: "Source for demo" }), { target: { value: "1" } });
    fireEvent.change(dialog.getByRole("textbox", { name: "User slug for demo" }), { target: { value: "chosen" } });
    expect(writes).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole("button", { name: "Adopt 3 assets" }));
    expect(await dialog.findByText(/Adopted 1 asset into your User library\. 2 could not be adopted\./)).toBeVisible();
    expect(dialog.getByRole("status")).toHaveFocus();
    expect(dialog.getByText("Destination already occupied")).toBeVisible();
    expect(dialog.getByText("Shared parent changed")).toBeVisible();
    expect(writes.mock.calls.map(([path]) => path)).toEqual([
      `${resourceB}/import-to-user/preview`, `${resourceB}/import-to-user/apply`,
      `/api/projects/${projectA.id}/import-to-user/preview`,
      `/api/projects/${projectA.id}/import-to-user/preview`, `/api/projects/${projectA.id}/import-to-user/apply`,
    ]);
    // Stale approval is not retried automatically; user explicitly confirms remaining items.
    fireEvent.click(dialog.getByRole("button", { name: "Adopt 2 remaining" }));
    expect(await dialog.findByText(/Adopted 1 asset into your User library\. 1 could not be adopted\./)).toBeVisible();
    expect(writes).toHaveBeenCalledTimes(8);
    expect(dialog.getByText("Destination already occupied")).toBeVisible();
    fireEvent.click(dialog.getByRole("button", { name: "Done" }));
    expect(checkbox).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Select project asset third" })).not.toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Select project asset second" })).toBeChecked();
  });

  it("adopts all selected project skills with one click and restores focus", async () => {
    const asset = fixture.pinnedInventory.items[0];
    const second = { ...asset, locator: { ...asset.locator, slug: "second" }, relativePath: ".claude/skills/second" };
    renderSkills({ rows: [], projects: { userImportWritesAvailable: true }, handle: async (input, init) => {
      const path = String(input);
      if (path === inventoryPath(projectA.id)) return okJson({ ...inventoryA, items: [asset, second] });
      if (path === inventoryPath(projectB.id)) return okJson(emptyInventory(projectB.id, "claude"));
      if (path.endsWith("/import-to-user/preview")) {
        const { destination } = JSON.parse(String(init?.body));
        return okJson({ ...fixture.installPreview, destination, operation: "import_to_user", effect: "create", pin: asset.pin });
      }
      if (path.endsWith("/import-to-user/apply")) {
        const { destination } = JSON.parse(String(init?.body));
        return okJson({ affected: [{ locator: destination, resultingDigest: asset.pin.installedDigest }] });
      }
    } });
    await screen.findByRole("checkbox", { name: "Select project asset second" });
    fireEvent.click(screen.getByRole("checkbox", { name: "Select all visible project skills" }));
    fireEvent.click(screen.getByRole("button", { name: "Adopt project assets (2)" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await screen.findByText("Adopted 2 assets into your User library.")).toBeVisible();
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "Select all visible project skills" })).toHaveFocus());
  });

  it("lets multi-source assets share one top source selector", async () => {
    const demo = fixture.pinnedInventory.items[0];
    const second = { ...demo, locator: { ...demo.locator, slug: "second" }, relativePath: ".claude/skills/second" };
    const altDemo = { ...demo, locator: { ...demo.locator, scope: { kind: "project", projectId: projectB.id } } };
    const altSecond = { ...second, locator: { ...second.locator, scope: { kind: "project", projectId: projectB.id } } };
    renderSkills({ rows: [], projects: { userImportWritesAvailable: true }, handle: async (input) => {
      const path = String(input);
      if (path === inventoryPath(projectA.id)) return okJson({ ...inventoryA, items: [demo, second] });
      if (path === inventoryPath(projectB.id)) return okJson({ ...inventoryB, items: [altDemo, altSecond] });
    } });
    fireEvent.click(await screen.findByRole("checkbox", { name: "Select project asset demo" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select project asset second" }));
    fireEvent.click(screen.getByRole("button", { name: "Review project adoption (2)" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Adopt project assets" }));
    const shared = dialog.getByRole("combobox", { name: "Source for all" });
    fireEvent.change(shared, { target: { value: `${projectB.id}:claude` } });
    expect(dialog.getByRole("combobox", { name: "Source for demo" })).toHaveValue("1");
    expect(dialog.getByRole("combobox", { name: "Source for second" })).toHaveValue("1");
  });

  it("adopts a project skill in one click without opening a dialog", async () => {
    const { locator: source, pin } = fixture.pinnedInventory.items[0];
    const destination = { ...source, scope: { kind: "user" } };
    const writes = vi.fn<FetchHandler>(async (input) => String(input).endsWith("/preview")
      ? okJson({ ...fixture.installPreview, operation: "import_to_user", effect: "create", destination, pin })
      : okJson({ affected: [{ locator: destination, resultingDigest: pin.installedDigest }] }));
    renderSkills({ rows: [], projects: { userImportWritesAvailable: true },
      handle: async (input, init) => init?.method === "POST" ? writes(input, init) : undefined });
    const button = await screen.findByRole("button", { name: "Adopt demo from Project A (Claude Code) into the User library" });
    fireEvent.click(button);
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(await screen.findByText("Adopted demo into your User library.")).toBeVisible();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(writes.mock.calls.map(([url]) => String(url).split("/").pop())).toEqual(["preview", "apply"]);
  });

  it("opens a concise rename dialog only when the default User name is occupied", async () => {
    const asset = fixture.pinnedInventory.items[0];
    const source = asset.locator;
    const first = { ...source, scope: { kind: "user" } };
    const destination = { ...first, slug: "project-demo" };
    const file = { digest: asset.pin.installedDigest, size: 128, executable: false };
    const reviewed = { ...fixture.installPreview, operation: "import_to_user", effect: "create",
      destination, destinationPath: "/example/user/skills/project-demo", pin: asset.pin,
      fileChanges: ["SKILL.md", "assets/template.md"].map((path) => ({ path, before: null, after: file })) };
    const resource = `/api/projects/${projectA.id}/import-to-user`;
    const writes = vi.fn<FetchHandler>(async (input, init) => {
      const path = String(input);
      const body = JSON.parse(String(init?.body));
      if (path === `${resource}/preview` && body.destination.slug === "demo") {
        return okJson({ code: "collision", error: "The destination is already occupied." }, { ok: false, status: 409 });
      }
      if (path === `${resource}/preview`) return okJson(reviewed);
      if (path === `${resource}/apply`) return okJson({ affected: [{ locator: destination, resultingDigest: reviewed.pin.installedDigest }] });
      throw new Error(`Unexpected request ${path}`);
    });
    renderSkills({
      rows: [],
      projects: { userImportWritesAvailable: true },
      handle: async (input, init) => init?.method === "POST" ? writes(input, init) : undefined,
    });
    const row = (await screen.findByRole("button", { name: "demo" })).closest("tr") as HTMLElement;
    const active = within(row).getAllByRole("cell").at(-1)!;
    const action = within(active).getByRole("button", { name: "Adopt demo from Project A (Claude Code) into the User library" });
    expect(active).toHaveTextContent(/^Adopt$/);
    expect(row).not.toHaveTextContent("Project only");
    expect(action).toHaveClass("action-pill--accent");
    expect(within(row).getByRole("checkbox", { name: "Select project asset demo" })).toBeVisible();
    fireEvent.click(action);
    const dialog = within(await screen.findByRole("dialog", { name: "Import to User" }));
    expect(screen.queryByRole("dialog", { name: "demo · Project" })).not.toBeInTheDocument();
    expect(dialog.getByText("Source").parentElement).toHaveTextContent(`${projectA.root}/${asset.relativePath}/SKILL.md`);
    expect(dialog.getByText("Destination").parentElement).toHaveTextContent("User library");
    expect(await dialog.findByText("The destination is already occupied.")).toBeVisible();
    expect(writes.mock.calls.map(([path]) => path)).toEqual([`${resource}/preview`, `${resource}/preview`]);
    fireEvent.change(dialog.getByRole("textbox", { name: "User slug" }), { target: { value: "project-demo" } });
    expect(dialog.queryByRole("button", { name: "Import asset" })).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: "Review import" }));
    expect(await dialog.findByText(reviewed.destinationPath)).toBeVisible();
    expect(dialog.getByText("2 files will be copied.")).toBeVisible();
    expect(dialog.queryByLabelText("File diff")).not.toBeInTheDocument();
    expect(dialog.queryByText("Installed digest")).not.toBeInTheDocument();
    expect(dialog.queryByText("Revision")).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: "Import asset" }));
    expect(await screen.findByText("Imported to the User library.")).toBeVisible();
    expect(writes.mock.calls.map(([path, init]) => [path, JSON.parse(String(init?.body))])).toEqual([
      [`${resource}/preview`, { operation: "import_to_user", source, destination: first, revision: reviewed.pin.revision }],
      [`${resource}/preview`, { operation: "import_to_user", source, destination: first, revision: reviewed.pin.revision }],
      [`${resource}/preview`, { operation: "import_to_user", source, destination, revision: reviewed.pin.revision }],
      [`${resource}/apply`, { token: reviewed.token, confirmed: true, source, destination }],
    ]);
  });
});

function ConfigsWithProjects({ search = "", filtersActive = false }: { search?: string; filtersActive?: boolean }) {
  const model = useProjectConfigs({ search, filtersActive });
  return (
    <>
      <table aria-label="Configs"><tbody><ProjectConfigRows model={model} /></tbody></table>
      {model.overlay}
    </>
  );
}

describe("project config rows", () => {
  function renderConfigs(projects: Partial<ProjectRegistry>, handle?: RouteHandler, props: { search?: string; filtersActive?: boolean } = {}) {
    const fetchMock = vi.fn<FetchHandler>(async (input, init) => {
      const path = String(input);
      const response = handle ? await handle(input, init) : undefined;
      if (response) return response;
      if (path === "/api/projects") return okJson({ ...registry, ...projects });
      const configs = /^\/api\/projects\/([^/]+)\/inventory\/claude\/configs$/.exec(path);
      if (configs) return okJson({
        scope: { kind: "project", projectId: configs[1] }, family: "configs", harness: "claude",
        values: { showTurnDuration: true }, recoveryRequired: false,
      });
      if (path.endsWith("/edit/claude/configs")) return okJson({ values: { showTurnDuration: true }, digest: null });
      throw new Error(`Unexpected request ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    return { ...renderWithAppProviders(<ConfigsWithProjects {...props} />), fetchMock };
  }

  it("lists each project's preference file with the project name, folder icon and harness", async () => {
    renderConfigs({});
    const rows = await screen.findAllByRole("row");
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Project A")).toBeVisible();
    expect(within(rows[0]).getByText(".claude/settings.json")).toBeVisible();
    expect(within(rows[0]).getByRole("img", { name: "Claude Code" })).toBeVisible();
    expect(await within(rows[0]).findByText("1")).toBeVisible();
    expect(within(rows[1]).getByText("Project B")).toBeVisible();
  });

  it("drops project rows for status and tag filters and matches the search", async () => {
    const { unmount } = renderConfigs({}, undefined, { filtersActive: true });
    await waitFor(() => expect(screen.queryAllByRole("row")).toHaveLength(0));
    unmount();
    renderConfigs({}, undefined, { search: "project b" });
    await waitFor(() => expect(screen.getAllByRole("row")).toHaveLength(1));
  });

  it("opens the project preferences and copies only the selected Boolean into User", async () => {
    if (preferencesPreview.operation !== "copy_preferences") throw new Error("Invalid fixture");
    const resource = `${resourceB}/copy-preferences`;
    const keys = ["showTurnDuration"];
    const source = { scope: inventoryB.scope, harness: "claude", family: "configs", keys };
    const destination = { ...source, scope: { kind: "user" } };
    const writes = vi.fn<FetchHandler>(async (input) => {
      const path = String(input);
      if (path === `${resource}/preview`) return okJson({
        ...preferencesPreview, destination, changes: [{ key: keys[0], before: false, after: true }],
      });
      if (path === `${resource}/apply`) return okJson({ affected: [{ locator: destination, resultingDigest: null }] });
      throw new Error(`Unexpected request ${path}`);
    });
    renderConfigs({ preferenceCopyWritesAvailable: true }, async (input, init) => init?.method === "POST" ? writes(input, init) : undefined);
    fireEvent.click(await screen.findByRole("button", { name: "Open Project B Claude Code preferences" }));
    const sheet = within(await screen.findByRole("dialog", { name: ".claude/settings.json · Project" }));
    const choice = await sheet.findByRole<HTMLOptionElement>("option", { name: /Project B.*→ User/ });
    fireEvent.change(sheet.getByRole("combobox", { name: "Project change" }), { target: { value: choice.value } });
    fireEvent.click(sheet.getByRole("button", { name: "Review change" }));
    const dialog = within(await screen.findByRole("dialog", { name: /^Copy preferences$/ }));
    fireEvent.click(dialog.getByRole("checkbox", { name: "showTurnDuration" }));
    previewChange(dialog);
    expect(await dialog.findByText("Before false → after true")).toBeVisible();
    fireEvent.click(dialog.getByRole("button", { name: "Apply change" }));
    expect(await screen.findByText("Project change applied.")).toBeVisible();
    expect(writes.mock.calls.map(([path, init]) => [path, JSON.parse(String(init?.body))])).toEqual([
      [`${resource}/preview`, { operation: "copy_preferences", source, destination }],
      [`${resource}/apply`, { token: preferencesPreview.token, confirmed: true, source, destination }],
    ]);
  });

  it("keeps the preferences read-only while preference copies are off", async () => {
    renderConfigs({});
    fireEvent.click(await screen.findByRole("button", { name: "Open Project A Claude Code preferences" }));
    const sheet = within(await screen.findByRole("dialog", { name: ".claude/settings.json · Project" }));
    expect(await sheet.findByText("showTurnDuration")).toBeVisible();
    expect(sheet.queryByRole("combobox", { name: "Project change" })).not.toBeInTheDocument();
  });
});
