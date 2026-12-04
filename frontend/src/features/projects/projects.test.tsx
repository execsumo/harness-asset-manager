import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import fixture from "../../../../tests/fixtures/projects/mock-responses.json";
import { ApiError } from "../../api/http";
import { errorJson, okJson } from "../../test/fetch";
import { renderWithAppProviders } from "../../test/render";
import { projectKeys, projectWorkspacePath, type Project, type ProjectInventory, type ProjectInventoryReader, type ProjectRegistry } from "./model";
import { ProjectScopeSwitcher } from "./navigation";
import { getProjectRouteElements } from "./routes";

const registry = fixture.registry as ProjectRegistry;
const [projectA, projectB] = registry.projects;
const inventoryA = fixture.pinnedInventory as ProjectInventory;
const inventoryB = fixture.changedInventory as ProjectInventory;
const skillsA = projectWorkspacePath(projectA.id, "skills");
const skillsB = projectWorkspacePath(projectB.id, "skills");

type FetchHandler = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

function renderProjects(route: string, readInventory?: ProjectInventoryReader, fetchHandler: FetchHandler = async () => okJson(registry)) {
  const fetchMock = vi.fn(fetchHandler);
  vi.stubGlobal("fetch", fetchMock);
  const result = renderWithAppProviders(
    <>
      <aside><ProjectScopeSwitcher /></aside>
      <main>
        <Routes>
          {getProjectRouteElements(readInventory)}
          <Route path="skills" element={<button type="button">Enable User skill</button>} />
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
  it("preserves User route entry points and makes only registry reads without an inventory reader", async () => {
    const { fetchMock } = renderProjects("/skills/use");
    expect(screen.getByRole("heading", { name: "User skills alias" })).toBeVisible();
    await screen.findByRole("option", { name: projectA.name });
    selectWorkspace(projectA.id);
    expect(await screen.findByText("Project inventory is unavailable in this build.")).toBeVisible();
    expect(screen.getByRole("link", { name: "Skills" })).toHaveAttribute("aria-current", "page");
    expect(screen.queryByRole("button", { name: /enable|install|apply/i })).not.toBeInTheDocument();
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
    const demo = screen.getByRole("button", { name: "demo" });
    expect(demo).toHaveAttribute("aria-expanded", "false");
    demo.focus();
    expect(demo).toHaveFocus();
    fireEvent.click(demo);
    expect(demo).toHaveAttribute("aria-expanded", "true");
    expect(document.getElementById(demo.getAttribute("aria-controls") ?? "")).toBeVisible();
    expect(screen.getByText("Available revision")).toBeVisible();

    selectWorkspace(projectA.id);
    expect(await screen.findByText("Pinned")).toBeVisible();
    expect(screen.queryByText("Available revision")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "demo" })).toHaveAttribute("aria-expanded", "false");
    const cached = queryClient.getQueryData(projectKeys.inventory(reader.mock.calls[1][0]));
    expect(cached).toEqual(inventoryB);
    reader.mockResolvedValue(inventoryB);
    selectWorkspace(projectB.id);
    expect(await screen.findByText("Locally modified")).toBeVisible();
    expect(screen.getByRole("button", { name: "demo" })).toHaveAttribute("aria-expanded", "false");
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
    expect(await screen.findByText("false")).toBeVisible();
    expect(screen.getByText("Not set")).toBeVisible();
    expect(screen.getByRole("alert")).toHaveTextContent("requires recovery");
    fireEvent.click(screen.getByRole("link", { name: "Agents" }));
    expect(await screen.findByRole("heading", { name: "No project agents found" })).toBeVisible();
    expect(reader.mock.calls.map(([locator]) => locator.family)).toEqual(["configs", "agents"]);
  });

  it("shows unsupported and disabled targets without running inventory reads", async () => {
    const reader = vi.fn<ProjectInventoryReader>();
    const route = projectWorkspacePath(projectA.id, "agents");
    renderProjects(route, reader, async () => okJson({ ...registry, projects: [{ ...projectA, enabledHarnesses: ["codex"] }] }));
    expect(await screen.findByText("Claude Code is disabled for this project.")).toBeVisible();
    const codex = screen.getByRole("link", { name: "Codex CLI" });
    fireEvent.click(codex);
    expect(await screen.findByText("This project target is unsupported.")).toBeVisible();
    expect(codex).toHaveAttribute("aria-current", "page");
    expect(reader).not.toHaveBeenCalled();
  });

  it("rejects a mismatched response and exposes an inventory retry", async () => {
    const reader = vi.fn<ProjectInventoryReader>().mockResolvedValueOnce(inventoryA).mockResolvedValueOnce(inventoryB);
    renderProjects(skillsB, reader);
    expect(await screen.findByRole("alert")).toHaveTextContent("does not match this project target");
    expect(screen.queryByRole("button", { name: "demo" })).not.toBeInTheDocument();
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
  it("registers, edits and unregisters via the Phase A API and restores dialog focus", async () => {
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
    await waitFor(() => expect(addButton).toHaveFocus());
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
    expect(await screen.findByRole("link", { name: projectA.name })).toHaveAttribute("href", skillsA);
    expect(screen.queryByRole("link", { name: "Alias" })).not.toBeInTheDocument();
  });
});
