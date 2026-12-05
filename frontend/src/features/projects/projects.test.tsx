import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Link, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import fixture from "../../../../tests/fixtures/projects/mock-responses.json";
import { ApiError } from "../../api/http";
import { errorJson, okJson } from "../../test/fetch";
import { renderWithAppProviders } from "../../test/render";
import { CONFIGS_KEYS } from "../configs/api/queries";
import type { ProjectActionPreview, ProjectActionRequest, ProjectActions, ProjectWriter } from "./actions";
import { readProjectInventory } from "./api";
import { projectKeys, projectWorkspacePath, type ProjectFamily, type Project, type ProjectInventory, type ProjectInventoryReader, type ProjectRegistry } from "./model";
import { ProjectTableRows, useProjectFamilyView } from "./ProjectWorkspace";
import { useAssetWorkspace } from "./workspace";
import { ProjectScopeSwitcher, withProject } from "./navigation";
import { getProjectRouteElements } from "./routes";

const registry = fixture.registry as ProjectRegistry;
const [projectA, projectB] = registry.projects;
const inventoryA = fixture.pinnedInventory as ProjectInventory;
const inventoryB = fixture.changedInventory as ProjectInventory;
const skillsA = projectWorkspacePath(projectA.id, "skills", "claude");
const skillsB = projectWorkspacePath(projectB.id, "skills", "claude");

type FetchHandler = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

function FamilyRoute({ family, reader, actions }: { family: ProjectFamily; reader?: ProjectInventoryReader; actions?: ProjectActions }) {
  const { projectId } = useAssetWorkspace();
  return <FamilyView key={projectId ?? "user"} family={family} reader={reader} actions={actions} />;
}

function FamilyView({ family, reader, actions }: { family: ProjectFamily; reader?: ProjectInventoryReader; actions?: ProjectActions }) {
  const emptyReader: ProjectInventoryReader = async (locator) => ({
    ...locator, family: "skills", items: [], recoveryRequired: false, issues: [],
  });
  const view = useProjectFamilyView(family, { search: "", status: "all" }, reader ?? emptyReader, actions);
  return <>
    <Link to={withProject("/agents", view.projectId)}>Agents</Link>
    {view.controls}
    {view.projectChrome}
    {view.empty}
    {view.showUser ? <button type="button">Enable User skill</button> : null}
    {view.rows.length > 0 ? <table><tbody><ProjectTableRows rows={view.rows} columns={family === "configs" ? 6 : 4} selectable={family !== "configs"} /></tbody></table> : null}
    {view.projectDetail}
  </>;
}

function renderProjects(route: string, readInventory?: ProjectInventoryReader, fetchHandler: FetchHandler = async () => okJson(registry),
  actions?: ProjectActions) {
  const fetchMock = vi.fn<FetchHandler>(async (path, init) => {
    const documentAsset = [...fixture.pinnedInventory.items, ...fixture.changedInventory.items]
      .find(({ locator }) => path === `/api/projects/${locator.scope.projectId}/edit/${locator.harness}/${locator.family}/${locator.slug}`);
    if (documentAsset && init?.method === "GET") {
      return okJson({ ...documentAsset, relativePath: `${documentAsset.relativePath}/SKILL.md`,
        content: "# Project skill", digest: documentAsset.pin.installedDigest });
    }
    if (String(path).endsWith("/edit/claude/configs") && init?.method === "GET") {
      return okJson({ values: { spinnerTipsEnabled: false }, digest: null });
    }
    return fetchHandler(path, init);
  });
  vi.stubGlobal("fetch", fetchMock);
  const result = renderWithAppProviders(
    <>
      <aside><ProjectScopeSwitcher /></aside>
      <main>
        <Routes>
          {getProjectRouteElements()}
          {(["skills", "agents", "configs"] as const).map((family) => (
            <Route key={family} path={family} element={<FamilyRoute family={family} reader={readInventory} actions={actions} />} />
          ))}
          <Route path="skills/use" element={<h2>User skills alias</h2>} />
          <Route path="overview" element={<h2>User overview</h2>} />
        </Routes>
      </main>
    </>,
    { route },
  );
  return { ...result, fetchMock };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function selectWorkspace(projectId: string) {
  fireEvent.change(screen.getByRole("combobox", { name: "Workspace" }), { target: { value: projectId } });
}

afterEach(() => vi.unstubAllGlobals());

describe("project workspaces", () => {
  it("preserves the family and User actions when choosing or clearing a project", async () => {
    const { fetchMock } = renderProjects("/skills");
    expect(screen.getByRole("button", { name: "Enable User skill" })).toBeEnabled();
    await screen.findByRole("option", { name: projectA.name });
    selectWorkspace(projectA.id);
    expect(await screen.findByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Enable User skill" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Project" }));
    expect(await screen.findByText("No matching Project skills.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Enable User skill" })).not.toBeInTheDocument();
    selectWorkspace("");
    expect(screen.getByRole("button", { name: "Enable User skill" })).toBeEnabled();
    expect(fetchMock.mock.calls.length).toBeGreaterThan(0);
    expect(fetchMock.mock.calls.every(([path, init]) => path === "/api/projects" && init?.method === "GET")).toBe(true);
  });

  it("isolates delayed A/B reads and closes same-slug details on a scope switch", async () => {
    const lateA = deferred<ProjectInventory>();
    const lateB = deferred<ProjectInventory>();
    const reader = vi.fn<ProjectInventoryReader>();
    reader.mockImplementationOnce(() => lateA.promise).mockImplementationOnce(() => lateB.promise).mockResolvedValue(inventoryA);
    const { queryClient, fetchMock } = renderProjects(skillsA, reader);
    const workspace = await screen.findByRole("combobox", { name: "Workspace" });
    await waitFor(() => expect(reader).toHaveBeenCalledTimes(1));
    expect(screen.getByRole("status", { name: "Loading project inventory…" })).toBeVisible();
    selectWorkspace(projectB.id);
    await waitFor(() => expect(reader).toHaveBeenCalledTimes(2));
    expect(reader.mock.calls[0][1].aborted).toBe(true);
    expect(reader.mock.calls.map(([locator]) => locator.scope.projectId)).toEqual([projectA.id, projectB.id]);
    await act(async () => lateA.resolve(inventoryA));
    expect(screen.queryByText("Pinned")).not.toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Loading project inventory…" })).toBeVisible();

    await act(async () => lateB.resolve(inventoryB));
    expect(await screen.findByText("Locally modified")).toBeVisible();
    expect(screen.getByText("Update available")).toBeVisible();
    const demo = screen.getByRole("button", { name: /^Open Project demo in Claude Code$/ });
    demo.focus();
    expect(demo).toHaveFocus();
    fireEvent.click(demo);
    expect(screen.getByRole("dialog", { name: "demo · Project" })).toBeVisible();
    expect(screen.getByText("Available revision")).toBeVisible();

    fireEvent.change(workspace, { target: { value: projectA.id } });
    expect(await screen.findByText("Pinned")).toBeVisible();
    expect(screen.queryByText("Available revision")).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    const cached = queryClient.getQueryData(projectKeys.inventory(reader.mock.calls[1][0]));
    expect(cached).toEqual(inventoryB);
    reader.mockResolvedValue(inventoryB);
    selectWorkspace(projectB.id);
    expect(await screen.findByText("Locally modified")).toBeVisible();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.every(([, init]) => init?.method === "GET")).toBe(true);
  });

  it("renders scoped Boolean preferences and empty inventories", async () => {
    const reader = vi.fn<ProjectInventoryReader>(async (locator) => {
      if (locator.family === "configs") return {
        ...locator, family: "configs", harness: "claude", recoveryRequired: true, values: { spinnerTipsEnabled: false },
      };
      return { ...locator, family: "agents", recoveryRequired: false, items: [] };
    });
    renderProjects(projectWorkspacePath(projectA.id, "configs"), reader);
    expect(await screen.findByRole("alert")).toHaveTextContent("requires recovery");
    fireEvent.click(screen.getByRole("button", { name: "Open Project Claude Code preferences" }));
    expect(await screen.findByText("false")).toBeVisible();
    expect(screen.getByText("Not set")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Close detail view" }));
    fireEvent.click(screen.getByRole("link", { name: "Agents" }));
    fireEvent.click(await screen.findByRole("button", { name: "Project" }));
    expect(await screen.findByText("No matching Project agents.")).toBeVisible();
    expect(reader.mock.calls.map(([locator]) => locator.family)).toEqual(["configs", "agents"]);
  });

  it("shows unsupported and disabled targets without running inventory reads", async () => {
    const reader = vi.fn<ProjectInventoryReader>();
    const route = projectWorkspacePath(projectA.id, "agents", "claude");
    const disabled = renderProjects(route, reader, async () => okJson({ ...registry, projects: [{ ...projectA, enabledHarnesses: ["codex"] }] }));
    expect(await screen.findByText("Claude Code disabled for this Project.")).toBeVisible();
    disabled.unmount();
    renderProjects(projectWorkspacePath(projectA.id, "agents", "codex"), reader);
    expect(await screen.findByText("This Project target is unsupported.")).toBeVisible();
    expect(reader).not.toHaveBeenCalled();
  });

  it("rejects a mismatched response and exposes an inventory retry", async () => {
    const reader = vi.fn<ProjectInventoryReader>().mockResolvedValueOnce(inventoryA).mockResolvedValueOnce(inventoryB);
    renderProjects(skillsB, reader);
    expect(await screen.findByRole("alert")).toHaveTextContent("does not match this project target");
    expect(screen.queryByRole("button", { name: /^Open Project demo in Claude Code$/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Locally modified")).toBeVisible();
  });

  it("handles remote denial and keeps the User switch available", async () => {
    const reader = vi.fn<ProjectInventoryReader>();
    renderProjects(skillsA, reader, async () => errorJson("Project access requires a local request", { status: 403 }));
    expect(await screen.findAllByText("Projects are available only when connected locally.")).toHaveLength(2);
    expect(screen.queryByRole("link", { name: "Add project" })).not.toBeInTheDocument();
    expect(reader).not.toHaveBeenCalled();
    selectWorkspace("");
    expect(screen.getByRole("button", { name: "Enable User skill" })).toBeEnabled();
  });

  it("shows inventory access denial and blocks a missing checkout before reading", async () => {
    const reader = vi.fn<ProjectInventoryReader>().mockRejectedValue(new ApiError("No remote access", "forbidden", 403));
    renderProjects(skillsA, reader, async () => okJson({ ...registry, projects: [projectA, { ...projectB, rootStatus: "missing" }] }));
    expect(await screen.findByText("Projects are available only when connected locally.")).toBeVisible();
    selectWorkspace(projectB.id);
    expect(await screen.findByText(/^Checkout missing/)).toBeVisible();
    expect(reader).toHaveBeenCalledTimes(1);
  });
});

describe("project registration", () => {
  it("opens a newly registered checkout and restores dialog focus when managing it", async () => {
    let records: Project[] = [];
    const writes: { path: string; method?: string; body: unknown }[] = [];
    renderProjects("/overview", undefined, async (input, init) => {
      const method = init?.method;
      if (method === "GET") return okJson({ ...registry, projects: records });
      const body = init?.body ? JSON.parse(String(init.body)) : null;
      writes.push({ path: String(input), method, body });
      if (method === "DELETE") {
        records = [];
        return okJson(null, { status: 204 });
      }
      const saved: Project = { ...projectA, ...body };
      records = [saved];
      return okJson(saved, { status: method === "POST" ? 201 : 200 });
    });

    fireEvent.click(await screen.findByRole("link", { name: "Add project" }));
    const addDialog = await screen.findByRole("dialog", { name: "Add project" });
    expect(within(addDialog).getByRole("button", { name: "Register project" })).toBeDisabled();
    await waitFor(() => expect(within(addDialog).getByRole("textbox", { name: "Project name" })).toHaveFocus());
    fireEvent.keyDown(addDialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    const addButton = screen.getByRole("button", { name: "Add project" });
    await waitFor(() => expect(addButton).toHaveFocus());
    expect(screen.getByRole("heading", { name: "No registered projects" })).toBeVisible();

    fireEvent.click(addButton);
    const editor = within(await screen.findByRole("dialog", { name: "Add project" }));
    fireEvent.change(editor.getByRole("textbox", { name: "Project name" }), { target: { value: " New project " } });
    fireEvent.change(editor.getByRole("textbox", { name: "Checkout path" }), { target: { value: projectA.root } });
    fireEvent.click(editor.getByRole("checkbox", { name: "Claude Code" }));
    fireEvent.click(editor.getByRole("button", { name: "Register project" }));
    await waitFor(() => expect(screen.getByRole("combobox", { name: "Workspace" })).toHaveDisplayValue("New project"));
    fireEvent.click(screen.getByRole("link", { name: "Manage projects" }));
    const edit = await screen.findByRole("button", { name: "Edit New project" });

    fireEvent.click(edit);
    const editDialog = within(await screen.findByRole("dialog", { name: "Edit project" }));
    expect(editDialog.getByRole("textbox", { name: "Checkout path" })).toHaveAttribute("readonly");
    fireEvent.change(editDialog.getByRole("textbox", { name: "Project name" }), { target: { value: "Renamed" } });
    fireEvent.click(editDialog.getByRole("checkbox", { name: "Claude Code" }));
    fireEvent.click(editDialog.getByRole("button", { name: "Save project" }));
    const unregister = await screen.findByRole("button", { name: "Unregister Renamed" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Edit Renamed" })).toHaveFocus());

    fireEvent.click(unregister);
    let confirmation = within(await screen.findByRole("dialog", { name: "Unregister Renamed?" }));
    fireEvent.click(confirmation.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(unregister).toHaveFocus();
    expect(writes).toHaveLength(2);
    fireEvent.click(unregister);
    confirmation = within(await screen.findByRole("dialog", { name: "Unregister Renamed?" }));
    fireEvent.click(confirmation.getByRole("button", { name: "Unregister" }));
    expect(await screen.findByRole("heading", { name: "No registered projects" })).toBeVisible();
    await waitFor(() => expect(screen.getByRole("button", { name: "Add project" })).toHaveFocus());
    expect(writes).toEqual([
      { path: "/api/projects", method: "POST", body: { name: "New project", root: projectA.root, enabledHarnesses: ["claude"] } },
      { path: `/api/projects/${projectA.id}`, method: "PATCH", body: { name: "Renamed", enabledHarnesses: [] } },
      { path: `/api/projects/${projectA.id}`, method: "DELETE", body: null },
    ]);
  });

  it("keeps the registry editor open and surfaces a rejected registration", async () => {
    renderProjects("/settings/projects?add=1", undefined, async (_input, init) => init?.method === "POST"
      ? errorJson("Choose a Git checkout root.", { status: 422, field: "error" }) : okJson(registry));
    const editor = within(await screen.findByRole("dialog", { name: "Add project" }));
    fireEvent.change(editor.getByRole("textbox", { name: "Project name" }), { target: { value: "Invalid" } });
    fireEvent.change(editor.getByRole("textbox", { name: "Checkout path" }), { target: { value: "/example/invalid" } });
    fireEvent.click(editor.getByRole("button", { name: "Register project" }));
    expect(await editor.findByRole("alert")).toHaveTextContent("Choose a Git checkout root.");
    expect(editor.getByRole("textbox", { name: "Project name" })).toHaveValue("Invalid");
  });

  it("shows the original registry record when registering a checkout alias", async () => {
    renderProjects("/settings/projects?add=1", undefined, async (_input, init) => init?.method === "POST"
      ? okJson(projectA, { status: 200 }) : okJson(registry));
    const editor = within(await screen.findByRole("dialog", { name: "Add project" }));
    fireEvent.change(editor.getByRole("textbox", { name: "Project name" }), { target: { value: "Alias" } });
    fireEvent.change(editor.getByRole("textbox", { name: "Checkout path" }), { target: { value: "/example/project-a-alias" } });
    fireEvent.click(editor.getByRole("button", { name: "Register project" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByRole("link", { name: projectA.name })).toHaveAttribute("href", projectWorkspacePath(projectA.id, "skills"));
    await waitFor(() => expect(screen.getByRole("button", { name: "Add project" })).toHaveFocus());
    expect(screen.queryByRole("link", { name: "Alias" })).not.toBeInTheDocument();
  });
});

const install = { ...fixture.installPreviewRequest, linkExisting: false } as ProjectActionRequest;
const installPreview = fixture.installPreview as ProjectActionPreview;
const copyPreferences = fixture.preferencePreviewRequest as ProjectActionRequest;
const preferencesPreview = fixture.preferencePreview as ProjectActionPreview;
const changedAsset = fixture.changedInventory.items[0];
const update = {
  operation: "update", destination: changedAsset.locator, source: null,
  revision: changedAsset.availableRevision, linkExisting: false,
} as ProjectActionRequest;
const resync = { ...update, operation: "resync", revision: null } as ProjectActionRequest;

function renderActions(options: readonly ProjectActionRequest[], route = skillsB, readInventory?: ProjectInventoryReader) {
  const preview = vi.fn<ProjectWriter["preview"]>().mockResolvedValue(installPreview);
  const apply = vi.fn<ProjectWriter["apply"]>().mockResolvedValue({
    affected: [{ locator: install.destination, resultingDigest: null }],
  });
  const reader = vi.fn<ProjectInventoryReader>(readInventory ?? (async ({ scope }) => scope.projectId === projectB.id ? inventoryB : inventoryA));
  const result = renderProjects(route, reader, undefined, { writer: { preview, apply }, getOptions: () => options });
  return { ...result, preview, apply, reader };
}

async function openChange(action: RegExp, dialogName = action) {
  const choice = await screen.findByRole<HTMLOptionElement>("option", { name: action });
  fireEvent.change(screen.getByRole("combobox", { name: "Project change" }), { target: { value: choice.value } });
  fireEvent.click(screen.getByRole("button", { name: "Review change" }));
  return within(await screen.findByRole("dialog", { name: dialogName }));
}

function previewChange(dialog: ReturnType<typeof within>) {
  fireEvent.click(dialog.getByRole("button", { name: "Preview change" }));
}

describe("injected project actions", () => {
  it("hides writes without capabilities, during recovery, and for choices outside the workspace", async () => {
    const readInventory: ProjectInventoryReader = async () => inventoryB;
    const baseline = renderProjects(skillsB, readInventory);
    expect(await screen.findByText("Locally modified")).toBeVisible();
    expect(screen.queryByRole("combobox", { name: "Project change" })).not.toBeInTheDocument();
    baseline.unmount();

    const outside = renderActions([install], skillsA);
    expect(await screen.findByText("Pinned")).toBeVisible();
    expect(screen.queryByRole("combobox", { name: "Project change" })).not.toBeInTheDocument();
    outside.unmount();

    renderActions([install], skillsB, async () => ({ ...inventoryB, recoveryRequired: true }));
    expect(await screen.findByRole("alert")).toHaveTextContent("requires recovery");
    expect(screen.queryByRole("combobox", { name: "Project change" })).not.toBeInTheDocument();
  });

  it("cancels a pending preview, restores focus and never applies its late response", async () => {
    const { preview, apply } = renderActions([install]);
    const pending = deferred<ProjectActionPreview>();
    preview.mockReturnValueOnce(pending.promise);
    const dialog = await openChange(/^Install/);
    previewChange(dialog);
    expect(preview).toHaveBeenCalledWith(projectB.id, install, expect.any(AbortSignal));
    fireEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(preview.mock.calls[0][2].aborted).toBe(true);
    await act(async () => pending.resolve(installPreview));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Review change" })).toHaveFocus());
    expect(apply).not.toHaveBeenCalled();
  });

  it("clears a pending preview and selection across same-slug workspace switches", async () => {
    const { preview, apply } = renderActions([install]);
    const pending = deferred<ProjectActionPreview>();
    preview.mockReturnValueOnce(pending.promise);
    const workspace = await screen.findByRole("combobox", { name: "Workspace" });
    const dialog = await openChange(/^Install/);
    previewChange(dialog);
    fireEvent.change(workspace, { target: { value: projectA.id } });
    expect(await screen.findByText("Pinned")).toBeVisible();
    expect(preview.mock.calls[0][2].aborted).toBe(true);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await act(async () => pending.resolve(installPreview));
    selectWorkspace(projectB.id);
    expect(await screen.findByRole("combobox", { name: "Project change" })).toHaveValue("");
    expect(screen.queryByRole("button", { name: "Apply change" })).not.toBeInTheDocument();
    expect(apply).not.toHaveBeenCalled();
  });

  it("surfaces preview errors and refuses wrong-scope and expired previews", async () => {
    const { preview, apply } = renderActions([install]);
    preview.mockRejectedValueOnce(new ApiError("That path is already occupied.", "collision", 409))
      .mockResolvedValueOnce({ ...installPreview, destination: { ...installPreview.destination, scope: inventoryA.scope } } as ProjectActionPreview)
      .mockResolvedValueOnce({ ...installPreview, expiresAt: "2000-01-01T00:00:00Z" });
    const dialog = await openChange(/^Install/);
    previewChange(dialog);
    expect(await dialog.findByRole("alert")).toHaveTextContent("That path is already occupied.");
    previewChange(dialog);
    expect(await dialog.findByRole("alert")).toHaveTextContent("does not match");
    previewChange(dialog);
    expect(await dialog.findByRole("alert")).toHaveTextContent("expired");
    expect(dialog.queryByRole("button", { name: "Apply change" })).not.toBeInTheDocument();
    expect(apply).not.toHaveBeenCalled();
  });

  it("reviews an install and refreshes only the affected project, harness and family after apply", async () => {
    const { apply, queryClient, reader } = renderActions([install]);
    const relevant = projectKeys.inventory(inventoryB);
    const unrelated = [projectKeys.inventory(inventoryA), projectKeys.inventory({ ...inventoryB, harness: "codex" }),
      projectKeys.inventory({ ...inventoryB, family: "agents" })];
    for (const key of unrelated) queryClient.setQueryData(key, "untouched");
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    const dialog = await openChange(/^Install/);
    expect(dialog.getByText(/Project A \(/)).toBeVisible();
    expect(dialog.getByText(/Project B \(/)).toBeVisible();
    previewChange(dialog);
    expect(await dialog.findByText(installPreview.destinationPath)).toBeVisible();
    expect(dialog.getByLabelText("File diff")).toHaveTextContent("+ assets/bytes.bin");
    fireEvent.click(dialog.getByRole("button", { name: "Apply change" }));
    expect(apply).toHaveBeenCalledExactlyOnceWith(projectB.id, { token: installPreview.token });
    expect(await screen.findByText("Project change applied.")).toBeVisible();
    expect(invalidate.mock.calls).toEqual([
      [{ queryKey: relevant, exact: true }],
      [{ queryKey: projectKeys.edit(inventoryB, fixture.installPreview.destination.slug), exact: true }],
    ]);
    expect(reader.mock.calls.map(([locator]) => projectKeys.inventory(locator))).toEqual([relevant, relevant]);
    for (const key of unrelated) expect(queryClient.getQueryState(key)?.isInvalidated).toBe(false);
  });

  it.each([
    { option: update, label: /^Update/, confirmation: /Replace the current files/, revision: changedAsset.availableRevision, effect: "replace" },
    { option: resync, label: /^Resync/, confirmation: /Restore the pinned revision/, revision: changedAsset.pin.revision, effect: "create" },
  ] as const)("requires explicit confirmation for $option.operation and clears a conflicted token", async ({ option, label, confirmation, revision, effect }) => {
    const { preview, apply, queryClient } = renderActions([option]);
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    preview.mockResolvedValue({ ...fixture.installPreview, destination: option.destination, operation: option.operation,
      effect, pin: { ...changedAsset.pin, revision } } as ProjectActionPreview);
    apply.mockRejectedValueOnce(new ApiError(fixture.staleApply.body.error, fixture.staleApply.body.code, fixture.staleApply.status));
    const dialog = await openChange(label);
    previewChange(dialog);
    const applyButton = await dialog.findByRole("button", { name: "Apply change" });
    expect(applyButton).toBeDisabled();
    fireEvent.click(applyButton);
    expect(apply).not.toHaveBeenCalled();
    fireEvent.click(dialog.getByRole("checkbox", { name: confirmation }));
    expect(applyButton).toBeEnabled();
    fireEvent.click(applyButton);
    expect(await dialog.findByRole("alert")).toHaveTextContent(fixture.staleApply.body.error);
    expect(invalidate.mock.calls).toEqual([
      [{ queryKey: projectKeys.inventory(inventoryB), exact: true }],
      [{ queryKey: projectKeys.edit(inventoryB, changedAsset.locator.slug), exact: true }],
    ]);
    expect(dialog.queryByRole("button", { name: "Apply change" })).not.toBeInTheDocument();
    previewChange(dialog);
    expect(await dialog.findByRole("button", { name: "Apply change" })).toBeDisabled();
    expect(apply).toHaveBeenCalledTimes(1);
  });

  it("refreshes the original destination when an already dispatched apply finishes after navigation", async () => {
    const { apply, queryClient } = renderActions([install]);
    const pending = deferred<Awaited<ReturnType<ProjectWriter["apply"]>>>();
    apply.mockReturnValueOnce(pending.promise);
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    const workspace = await screen.findByRole("combobox", { name: "Workspace" });
    const dialog = await openChange(/^Install/);
    previewChange(dialog);
    fireEvent.click(await dialog.findByRole("button", { name: "Apply change" }));
    fireEvent.change(workspace, { target: { value: projectA.id } });
    expect(await screen.findByText("Pinned")).toBeVisible();
    await act(async () => pending.resolve({ affected: [{ locator: install.destination, resultingDigest: null }] }));
    expect(invalidate.mock.calls).toEqual([
      [{ queryKey: projectKeys.inventory(inventoryB), exact: true }],
      [{ queryKey: projectKeys.edit(inventoryB, fixture.installPreview.destination.slug), exact: true }],
    ]);
    expect(screen.queryByText("Project change applied.")).not.toBeInTheDocument();
  });

  it("copies only selected allowlisted Boolean values and displays the exact settings patch", async () => {
    const route = projectWorkspacePath(projectB.id, "configs");
    const { preview, apply } = renderActions([copyPreferences], route, async () => ({
      scope: inventoryB.scope, family: "configs", harness: "claude", values: {}, recoveryRequired: false,
    }));
    if (copyPreferences.operation !== "copy_preferences" || preferencesPreview.operation !== "copy_preferences") throw new Error("Invalid fixture");
    const keys = ["spinnerTipsEnabled"] as const;
    const source = { ...copyPreferences.source, keys: [...keys] };
    const destination = { ...copyPreferences.destination, keys: [...keys] };
    const selectedPreview = { ...preferencesPreview, destination,
      changes: preferencesPreview.changes.filter(({ key }) => key === keys[0]) };
    preview.mockResolvedValue(selectedPreview);
    apply.mockResolvedValue({ affected: [{ locator: destination, resultingDigest: null }] });
    const dialog = await openChange(/^Copy preferences/);
    expect(dialog.getByRole("button", { name: "Preview change" })).toBeDisabled();
    fireEvent.click(dialog.getByRole("checkbox", { name: "spinnerTipsEnabled" }));
    previewChange(dialog);
    expect(preview).toHaveBeenCalledWith(projectB.id, { operation: "copy_preferences", source, destination }, expect.any(AbortSignal));
    expect(await dialog.findByText("Before not set → after false")).toBeVisible();
    expect(dialog.getByText(preferencesPreview.destinationPath)).toBeVisible();
    expect(dialog.queryByText("showTurnDuration")).not.toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: "Apply change" }));
    expect(apply).toHaveBeenCalledExactlyOnceWith(projectB.id, { token: preferencesPreview.token },
      expect.objectContaining({ operation: "copy_preferences", destination }));
    expect(await screen.findByText("Project change applied.")).toBeVisible();
  });

  it("anchors a copy into User to its source project and refreshes the User config list only", async () => {
    if (copyPreferences.operation !== "copy_preferences" || preferencesPreview.operation !== "copy_preferences") throw new Error("Invalid fixture");
    const option = { ...copyPreferences, source: copyPreferences.destination, destination: copyPreferences.source };
    const { preview, apply, queryClient } = renderActions([option], projectWorkspacePath(projectB.id, "configs"), async () => ({
      scope: inventoryB.scope, family: "configs", harness: "claude", values: { showTurnDuration: true }, recoveryRequired: false,
    }));
    const keys = ["showTurnDuration" as const];
    const destination = { ...option.destination, keys };
    const changes = preferencesPreview.changes.filter(({ key }) => key === keys[0]);
    const userPreview = { ...preferencesPreview, destination, changes, destinationPath: "/example/user/.claude/settings.json" };
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    preview.mockResolvedValueOnce({ ...userPreview, changes: preferencesPreview.changes }).mockResolvedValueOnce(userPreview);
    apply.mockResolvedValue({ affected: [{ locator: destination, resultingDigest: null }] });
    const dialog = await openChange(/^Copy preferences/);
    fireEvent.click(dialog.getByRole("checkbox", { name: "showTurnDuration" }));
    previewChange(dialog);
    expect(await dialog.findByRole("alert")).toHaveTextContent("does not match");
    expect(dialog.queryByRole("button", { name: "Apply change" })).not.toBeInTheDocument();
    previewChange(dialog);
    fireEvent.click(await dialog.findByRole("button", { name: "Apply change" }));
    expect(preview).toHaveBeenLastCalledWith(projectB.id, { ...option, source: { ...option.source, keys }, destination }, expect.any(AbortSignal));
    expect(apply).toHaveBeenCalledExactlyOnceWith(projectB.id, { token: preferencesPreview.token },
      expect.objectContaining({ operation: "copy_preferences", destination }));
    expect(await screen.findByText("Project change applied.")).toBeVisible();
    expect(invalidate).toHaveBeenCalledExactlyOnceWith({ queryKey: CONFIGS_KEYS.list() });
  });
});

const transferRegistry = { ...registry, transferWritesAvailable: true };
const selectionToken = "00000000-0000-4000-8000-00000000000d";
const assetPath = `/api/projects/${projectB.id}`;
const targetInventoryPath = `${assetPath}/inventory/claude/skills`;
const sourceInventoryPath = `/api/projects/${projectA.id}/inventory/claude/skills`;
const userSourcesPath = `${assetPath}/user-sources/claude/skills`;

function renderTransfers(handle: FetchHandler, options: {
  available?: boolean; recovery?: boolean; localStatus?: "missing" | "unmanaged"; resyncAvailable?: boolean;
} = {}) {
  return renderProjects(skillsB, readProjectInventory, (path, init) => {
    if (path === "/api/projects") return Promise.resolve(okJson({ ...transferRegistry, transferWritesAvailable: options.available ?? true }));
    if (path === targetInventoryPath) return Promise.resolve(okJson({
      ...fixture.changedInventory,
      recoveryRequired: options.recovery ?? false,
      items: [{
        ...changedAsset, localStatus: options.localStatus ?? changedAsset.localStatus,
        pin: options.localStatus === "unmanaged" ? null : changedAsset.pin,
        resyncAvailable: options.resyncAvailable ?? true,
      }],
    }));
    if (path === sourceInventoryPath) return Promise.resolve(okJson(inventoryA));
    if (path === userSourcesPath) return Promise.resolve(okJson(["demo", "new-demo"].map((slug) => ({
      scope: { kind: "user" }, harness: "claude", family: "skills", slug,
    }))));
    return handle(path, init);
  });
}

function selectInstallSource(form: ReturnType<typeof within>, projectSource: boolean) {
  fireEvent.change(form.getByRole("combobox", { name: "Source location" }), {
    target: { value: projectSource ? `${projectA.id}:claude` : "user" },
  });
  fireEvent.change(form.getByRole("textbox", { name: "Destination slug" }), { target: { value: "demo-copy" } });
}

describe("live project transfer bindings", () => {
  it("requests an exact link only after the user selects it for an unmanaged destination", async () => {
    const { locator: destination } = changedAsset;
    const writes = vi.fn<FetchHandler>(async (path) => {
      if (path === `${assetPath}/capture`) return okJson({
        sourceId: fixture.installPreview.pin.sourceId, revision: fixture.installPreview.pin.revision, selectionToken,
      });
      if (path === `${assetPath}/preview`) return okJson({ ...fixture.installPreview, destination, effect: "link" });
      throw new Error(`Unexpected request ${path}`);
    });
    renderTransfers(writes, { localStatus: "unmanaged" });
    fireEvent.click(await screen.findByRole("button", { name: "Install skills" }));
    const form = within(screen.getByRole("form", { name: "Install project asset" }));
    selectInstallSource(form, false);
    fireEvent.change(await form.findByRole("combobox", { name: "Source asset" }), { target: { value: "demo" } });
    fireEvent.change(form.getByRole("textbox", { name: "Destination slug" }), { target: { value: destination.slug } });
    fireEvent.click(form.getByRole("checkbox", { name: /Link the existing files/ }));
    fireEvent.click(form.getByRole("button", { name: "Capture revision" }));
    fireEvent.click(await form.findByRole("button", { name: "Review link" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Link existing files" }));
    previewChange(dialog);
    expect(await dialog.findByText(fixture.installPreview.destinationPath)).toBeVisible();
    expect(JSON.parse(String(writes.mock.calls[1][1]?.body))).toMatchObject({ destination, linkExisting: true });
    expect(writes.mock.calls.map(([path]) => path)).toEqual([`${assetPath}/capture`, `${assetPath}/preview`]);
  });

  it.each([true, false])("captures a verified revision and reviews it before applying (Project source %s)", async (projectSource) => {
    const capturePath = projectSource ? `/api/projects/${projectA.id}/capture` : `${assetPath}/capture`;
    const source = projectSource ? fixture.installPreviewRequest.source
      : { scope: { kind: "user" }, harness: "claude", family: "skills", slug: "demo" };
    const writes = vi.fn<FetchHandler>(async (path) => {
      if (path === capturePath) return okJson({
        sourceId: fixture.installPreview.pin.sourceId, revision: fixture.installPreview.pin.revision, selectionToken,
      });
      if (path === `${assetPath}/preview`) return okJson(fixture.installPreview);
      if (path === `${assetPath}/apply`) return okJson({
        affected: [{ locator: fixture.installPreview.destination, resultingDigest: fixture.installPreview.pin.installedDigest }],
      });
      throw new Error(`Unexpected request ${path}`);
    });
    const { fetchMock } = renderTransfers(writes);
    fireEvent.click(await screen.findByRole("button", { name: "Install skills" }));
    const form = within(screen.getByRole("form", { name: "Install project asset" }));
    selectInstallSource(form, projectSource);
    const picker = await form.findByRole("combobox", { name: "Source asset" });
    expect(form.getByRole("button", { name: "Capture revision" })).toBeDisabled();
    fireEvent.change(picker, { target: { value: "demo" } });
    expect(writes).not.toHaveBeenCalled();
    fireEvent.click(form.getByRole("button", { name: "Capture revision" }));
    fireEvent.click(await form.findByRole("button", { name: "Review install" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Install" }));
    expect(dialog.getByText(projectSource ? /Project A \(\/example\/project-a\)/ : "User canonical store / Claude Code / demo")).toBeVisible();
    expect(writes.mock.calls.map(([path]) => path)).toEqual([capturePath]);
    previewChange(dialog);
    expect(await dialog.findByText(fixture.installPreview.destinationPath)).toBeVisible();
    expect(dialog.getByText("Installed digest")).toBeVisible();
    expect(dialog.getByLabelText("File diff")).toHaveTextContent("SKILL.md");
    expect(writes.mock.calls.map(([path]) => path)).toEqual([capturePath, `${assetPath}/preview`]);
    fireEvent.click(dialog.getByRole("button", { name: "Apply change" }));
    expect(await screen.findByText("Project change applied.")).toBeVisible();
    expect(writes.mock.calls.map(([path, init]) => [path, init?.method, JSON.parse(String(init?.body))])).toEqual([
      [capturePath, "POST", { source, saveAsOrigin: false }],
      [`${assetPath}/preview`, "POST", { ...fixture.installPreviewRequest, source, selectionToken, linkExisting: false }],
      [`${assetPath}/apply`, "POST", { token: fixture.installPreview.token }],
    ]);
    expect(fetchMock.mock.calls.every(([path]) => String(path).startsWith("/api/projects"))).toBe(true);
    expect(fetchMock.mock.calls.some(([path]) => path === sourceInventoryPath)).toBe(projectSource);
    expect(fetchMock.mock.calls.some(([path]) => path === userSourcesPath)).toBe(!projectSource);
  });

  it("renders the occupied destination diff with no apply action", async () => {
    const writes = vi.fn<FetchHandler>(async (path) => {
      if (path === `${assetPath}/capture`) return okJson({
        sourceId: fixture.installPreview.pin.sourceId, revision: fixture.installPreview.pin.revision, selectionToken,
      });
      if (path === `${assetPath}/preview`) return new Response(JSON.stringify({
        code: "collision", error: "The destination is occupied or already pinned.",
        destination: fixture.installPreview.destination, destinationPath: fixture.installPreview.destinationPath,
        diff: "@@ -1 +1 @@\n-old instructions\n+new instructions", fileChanges: [],
      }), { status: 409 });
      throw new Error(`Unexpected request ${path}`);
    });
    renderTransfers(writes);
    fireEvent.click(await screen.findByRole("button", { name: "Install skills" }));
    const form = within(screen.getByRole("form", { name: "Install project asset" }));
    selectInstallSource(form, false);
    fireEvent.change(await form.findByRole("combobox", { name: "Source asset" }), { target: { value: "demo" } });
    fireEvent.click(form.getByRole("button", { name: "Capture revision" }));
    fireEvent.click(await form.findByRole("button", { name: "Review install" }));
    const dialog = within(screen.getByRole("dialog", { name: "Install" }));
    previewChange(dialog);
    expect(await dialog.findByRole("alert")).toHaveTextContent("destination is occupied");
    expect(dialog.getByText(fixture.installPreview.destinationPath)).toBeVisible();
    expect(dialog.getByLabelText("File diff")).toHaveTextContent("+new instructions");
    expect(dialog.queryByRole("button", { name: "Apply change" })).not.toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Close" })).toBeEnabled();
    expect(writes.mock.calls.map(([path]) => path)).toEqual([`${assetPath}/capture`, `${assetPath}/preview`]);
  });

  it("uses the live update selection and only sends replacement confirmation after reviewing local changes", async () => {
    const { locator, pin, availableRevision } = changedAsset;
    const writes = vi.fn<FetchHandler>(async (path) => {
      if (path === `${assetPath}/check-updates`) return okJson({
        target: locator, sourceStatus: "update_available", localStatus: "modified", availableRevision, selectionToken,
      });
      if (path === `${assetPath}/preview`) return okJson({
        ...fixture.installPreview, operation: "update", effect: "replace", destination: locator,
        pin: { ...pin, revision: availableRevision },
        localChanges: [{ path: ".claude/skills/demo/local.txt", before: null, after: { digest: pin.installedDigest, size: 10, executable: false } }],
      });
      if (path === `${assetPath}/apply`) return okJson({ affected: [{ locator, resultingDigest: pin.installedDigest }] });
      throw new Error(`Unexpected request ${path}`);
    });
    renderTransfers(writes);
    fireEvent.click(await screen.findByRole("button", { name: /^Open Project demo in Claude Code$/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Check for updates" }));
    fireEvent.click(await screen.findByRole("button", { name: "Review update" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Update" }));
    previewChange(dialog);
    const local = within(await dialog.findByRole("region", { name: "Local changes since the pin" }));
    expect(local.getByText(".claude/skills/demo/local.txt")).toBeVisible();
    expect(local.getByText(pin.installedDigest)).toBeVisible();
    const apply = dialog.getByRole("button", { name: "Apply change" });
    expect(apply).toBeDisabled();
    fireEvent.click(apply);
    expect(writes).toHaveBeenCalledTimes(2);
    fireEvent.click(dialog.getByRole("checkbox", { name: "Replace the current files at this destination" }));
    fireEvent.click(apply);
    expect(await screen.findByText("Project change applied.")).toBeVisible();
    expect(writes.mock.calls.map(([path, init]) => [path, JSON.parse(String(init?.body))])).toEqual([
      [`${assetPath}/check-updates`, { target: locator }],
      [`${assetPath}/preview`, { operation: "update", destination: locator, source: null, revision: availableRevision, selectionToken, linkExisting: false }],
      [`${assetPath}/apply`, { token: fixture.installPreview.token, confirmReplacement: true }],
    ]);
  });

  it("requires an explicit reconnect decision and sends the pinned revision for server verification", async () => {
    const writes = vi.fn<FetchHandler>(async (path) => {
      if (path === `${assetPath}/reconnect-source`) return okJson({ target: changedAsset.locator, pin: changedAsset.pin });
      throw new Error(`Unexpected request ${path}`);
    });
    renderTransfers(writes);
    fireEvent.click(await screen.findByRole("button", { name: /^Open Project demo in Claude Code$/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Reconnect source" }));
    const form = within(screen.getByRole("form", { name: "Reconnect project source" }));
    fireEvent.change(form.getByRole("combobox", { name: "Source location" }), { target: { value: "user" } });
    const slug = await form.findByRole("combobox", { name: "Source asset" });
    fireEvent.change(slug, { target: { value: "demo" } });
    const reconnect = form.getByRole("button", { name: "Verify and reconnect" });
    const confirm = form.getByRole("checkbox");
    expect(reconnect).toBeDisabled();
    fireEvent.click(confirm);
    expect(reconnect).toBeEnabled();
    fireEvent.change(slug, { target: { value: "new-demo" } });
    expect(reconnect).toBeDisabled();
    expect(writes).not.toHaveBeenCalled();
    fireEvent.click(confirm);
    fireEvent.click(reconnect);
    expect(await screen.findByText("Project source reconnected.")).toBeVisible();
    expect(writes.mock.calls.map(([path, init]) => [path, JSON.parse(String(init?.body))])).toEqual([
      [`${assetPath}/reconnect-source`, {
        target: changedAsset.locator, source: { scope: { kind: "user" }, harness: "claude", family: "skills", slug: "new-demo" },
        verifiedRevision: changedAsset.pin.revision, confirmed: true,
      }],
    ]);
  });

  it("uses the cached pin for resync and still requires confirmation when restoring a missing asset", async () => {
    const writes = vi.fn<FetchHandler>(async (path) => {
      if (path === `${assetPath}/preview`) return okJson({
        ...fixture.installPreview, operation: "resync", destination: changedAsset.locator, pin: changedAsset.pin,
      });
      if (path === `${assetPath}/apply`) return okJson({
        affected: [{ locator: changedAsset.locator, resultingDigest: changedAsset.pin.installedDigest }],
      });
      throw new Error(`Unexpected request ${path}`);
    });
    renderTransfers(writes, { localStatus: "missing" });
    fireEvent.click(await screen.findByRole("button", { name: /^Open Project demo in Claude Code$/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Resync" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Resync" }));
    previewChange(dialog);
    const apply = await dialog.findByRole("button", { name: "Apply change" });
    expect(apply).toBeDisabled();
    fireEvent.click(dialog.getByRole("checkbox", { name: "Restore the pinned revision at this destination" }));
    fireEvent.click(apply);
    expect(await screen.findByText("Project change applied.")).toBeVisible();
    expect(writes.mock.calls.map(([path, init]) => [path, JSON.parse(String(init?.body))])).toEqual([
      [`${assetPath}/preview`, {
        operation: "resync", destination: changedAsset.locator, source: null, revision: changedAsset.pin.revision,
        selectionToken: null, linkExisting: false,
      }],
      [`${assetPath}/apply`, { token: fixture.installPreview.token }],
    ]);
  });

  it.each([{ available: false }, { recovery: true }])("keeps the workspace read-only with %j", async (options) => {
    const writes = vi.fn<FetchHandler>();
    renderTransfers(writes, options);
    expect(await screen.findByText("Locally modified")).toBeVisible();
    for (const name of ["Install skills", "Resync", "Check for updates", "Reconnect source"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(writes).not.toHaveBeenCalled();
  });

  it("keeps resync hidden when the pin snapshot is unavailable and stops on capture denial", async () => {
    const writes = vi.fn<FetchHandler>(async () => errorJson("Project access requires a local request.", { status: 403 }));
    renderTransfers(writes, { resyncAvailable: false });
    fireEvent.click(await screen.findByRole("button", { name: "Install skills" }));
    expect(screen.queryByRole("button", { name: "Resync" })).not.toBeInTheDocument();
    const form = within(screen.getByRole("form", { name: "Install project asset" }));
    selectInstallSource(form, false);
    fireEvent.change(await form.findByRole("combobox", { name: "Source asset" }), { target: { value: "demo" } });
    fireEvent.click(form.getByRole("button", { name: "Capture revision" }));
    expect(await form.findByRole("alert")).toHaveTextContent("Project access requires a local request.");
    expect(form.queryByRole("button", { name: "Review install" })).not.toBeInTheDocument();
    expect(writes).toHaveBeenCalledTimes(1);
  });

  it("aborts a pending capture when changing workspace and drops its late selection", async () => {
    const pending = deferred<Response>();
    const writes = vi.fn<FetchHandler>(() => pending.promise);
    renderTransfers(writes);
    fireEvent.click(await screen.findByRole("button", { name: "Install skills" }));
    const form = within(screen.getByRole("form", { name: "Install project asset" }));
    selectInstallSource(form, false);
    fireEvent.change(await form.findByRole("combobox", { name: "Source asset" }), { target: { value: "demo" } });
    fireEvent.click(form.getByRole("button", { name: "Capture revision" }));
    expect(writes).toHaveBeenCalledTimes(1);
    selectWorkspace(projectA.id);
    expect(await screen.findByText("Pinned")).toBeVisible();
    expect(writes.mock.calls[0][1]?.signal?.aborted).toBe(true);
    await act(async () => pending.resolve(okJson({
      sourceId: fixture.installPreview.pin.sourceId, revision: fixture.installPreview.pin.revision, selectionToken,
    })));
    selectWorkspace(projectB.id);
    fireEvent.click(await screen.findByRole("button", { name: "Install skills" }));
    expect(screen.queryByRole("button", { name: "Review install" })).not.toBeInTheDocument();
    expect(writes).toHaveBeenCalledTimes(1);
  });
});

describe("native project import and preference copy controls", () => {
  it("imports a clean asset only after review and sends the exact confirmed endpoints", async () => {
    const source = fixture.pinnedInventory.items[0].locator;
    const destination = { ...source, scope: { kind: "user" }, slug: "project-demo" };
    const reviewed = { ...fixture.installPreview, operation: "import_to_user", effect: "create",
      destination, destinationPath: "/example/user/skills/project-demo", pin: fixture.pinnedInventory.items[0].pin };
    const resource = `/api/projects/${projectA.id}/import-to-user`;
    const writes = vi.fn<FetchHandler>(async (path) => {
      if (path === `${resource}/preview`) return okJson(reviewed);
      if (path === `${resource}/apply`) return okJson({
        affected: [{ locator: destination, resultingDigest: reviewed.pin.installedDigest }],
      });
      throw new Error(`Unexpected request ${path}`);
    });
    renderProjects(skillsA, readProjectInventory, async (path, init) => {
      if (path === "/api/projects") return okJson({ ...registry, userImportWritesAvailable: true });
      if (path === sourceInventoryPath) return okJson(inventoryA);
      return writes(path, init);
    });
    fireEvent.click(await screen.findByRole("button", { name: /^Open Project demo in Claude Code$/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Import to User" }));
    fireEvent.change(screen.getByRole("textbox", { name: "User slug" }), { target: { value: "project-demo" } });
    fireEvent.click(screen.getByRole("button", { name: "Review import" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Import to User" }));
    expect(writes).not.toHaveBeenCalled();
    previewChange(dialog);
    expect(await dialog.findByText(reviewed.destinationPath)).toBeVisible();
    expect(writes).toHaveBeenCalledTimes(1);
    fireEvent.click(dialog.getByRole("button", { name: "Apply change" }));
    expect(await screen.findByText("Imported to the User library.")).toBeVisible();
    expect(writes.mock.calls.map(([path, init]) => [path, JSON.parse(String(init?.body))])).toEqual([
      [`${resource}/preview`, { operation: "import_to_user", source, destination, revision: reviewed.pin.revision }],
      [`${resource}/apply`, { token: reviewed.token, confirmed: true, source, destination }],
    ]);
  });

  it("copies only the selected Boolean and anchors a User destination to the source project", async () => {
    if (preferencesPreview.operation !== "copy_preferences") throw new Error("Invalid fixture");
    const resource = `${assetPath}/copy-preferences`;
    const keys = ["showTurnDuration"];
    const source = { scope: inventoryB.scope, harness: "claude", family: "configs", keys };
    const destination = { ...source, scope: { kind: "user" } };
    const writes = vi.fn<FetchHandler>(async (path) => {
      if (path === `${resource}/preview`) return okJson({
        ...preferencesPreview, destination, changes: [{ key: keys[0], before: false, after: true }],
      });
      if (path === `${resource}/apply`) return okJson({ affected: [{ locator: destination, resultingDigest: null }] });
      throw new Error(`Unexpected request ${path}`);
    });
    renderProjects(projectWorkspacePath(projectB.id, "configs"), readProjectInventory, async (path, init) => {
      if (path === "/api/projects") return okJson({ ...registry, preferenceCopyWritesAvailable: true });
      if (path === `${assetPath}/inventory/claude/configs`) return okJson({
        scope: inventoryB.scope, family: "configs", harness: "claude", values: { showTurnDuration: true }, recoveryRequired: false,
      });
      return writes(path, init);
    });
    const dialog = await openChange(/Project B.*→ User/, /^Copy preferences$/);
    expect(dialog.queryByRole("checkbox", { name: "spinnerTipsEnabled" })).not.toBeInTheDocument();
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
});
