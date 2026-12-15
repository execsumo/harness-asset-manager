import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import fixture from "../../../../tests/fixtures/projects/mock-responses.json";
import { errorJson, okJson } from "../../test/fetch";
import { createTestQueryClient, renderWithAppProviders } from "../../test/render";
import { projectRecoveryKey, type ProjectRecoveryTransaction } from "./lifecycle";
import { LEGACY_PROJECT_SETTINGS_PATH, projectKeys, type ProjectRegistry } from "./model";
import { ProjectRecoveryPanel } from "./ProjectRecoveryPanel";
import { ProjectsSettingsSection } from "./ProjectsSettingsSection";
import { getProjectRouteElements } from "./routes";

const registry = fixture.registry as ProjectRegistry;
const [alpha, beta] = registry.projects;
const recoveryPath = (id: string) => `/api/projects/${id}/recovery`;
const inventoryKey = (id: string) => projectKeys.inventory({
  scope: { kind: "project", projectId: id }, harness: "claude", family: "skills",
});
const transaction: ProjectRecoveryTransaction = {
  transactionId: "10f1bc3b-ebcc-4e02-bcfb-cb126af4cb56",
  purpose: "asset_transfer",
  status: "confirmable",
  relativePaths: [".claude/skills/example/SKILL.md"],
  guidance: "Confirm the published transaction to clear the recovery block.",
};
const retainedPath = `project-publication/${alpha.id.replaceAll("-", "")}/${transaction.transactionId.replaceAll("-", "")}`;
const manual: ProjectRecoveryTransaction = {
  ...transaction, purpose: "copy_preferences", status: "manual", relativePaths: [".claude/settings.json"],
  retainedPath,
  guidance: "Compare the live settings with the retained backup before editing.",
};
const writeSettings = {
  transfers: { configured: false, available: false, reason: "disabled" },
  userImports: { configured: true, available: false, reason: "restart_required" },
  preferenceCopies: { configured: true, available: true, reason: "available" },
};

function recoveryResponse(...transactions: ProjectRecoveryTransaction[]) {
  return okJson({ transactions, guidance: null });
}

type FetchHandler = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

function renderSettings(handler: FetchHandler, route = "/settings", settings = () => writeSettings) {
  const fetchMock = vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (path === "/api/projects/write-settings") return okJson(settings());
    if (String(path).endsWith("/recovery")) return recoveryResponse();
    return handler(path, init);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { ...renderWithAppProviders(<ProjectsSettingsSection />, { route }), fetchMock };
}

function rowOf(element: HTMLElement) {
  return within(element.closest(".settings-row") as HTMLElement);
}

afterEach(() => vi.unstubAllGlobals());

describe("Settings → Projects section", () => {
  it("lists each project as a settings row with its path, harness logos and quiet actions", async () => {
    renderSettings(async () => okJson(registry));
    const section = await screen.findByRole("region", { name: "Projects" });
    expect(within(section).getByRole("heading", { level: 2, name: "Projects" })).toBeVisible();
    expect(await within(section).findByText(alpha.name)).toBeVisible();
    // Names are plain text now, not links into a project workspace.
    expect(within(section).queryByRole("link")).not.toBeInTheDocument();
    expect(within(section).getByText(alpha.root)).toHaveClass("settings-path");
    expect(within(section).getAllByRole("img", { name: "Enabled harnesses: Claude Code, Codex CLI" })).toHaveLength(2);
    expect(within(section).getByRole("button", { name: `Edit ${alpha.name}` })).toHaveClass("project-text-action");
    expect(within(section).getByRole("button", { name: `Unregister ${beta.name}` })).toHaveClass("project-text-action--danger");
    expect(within(section).getByRole("button", { name: "Add project" })).toHaveClass("action-pill");
    expect(within(section).queryByRole("button", { name: /^Relink/ })).not.toBeInTheDocument();
  });

  it("verifies a changed filesystem ID in place only after confirmation", async () => {
    const deviceChangeReview = "a".repeat(64);
    let project: typeof alpha = { ...alpha, rootStatus: "device_changed", deviceChangeReview };
    const { fetchMock } = renderSettings(async (_path, init) => {
      if (init?.method === "POST") {
        project = { ...alpha, rootStatus: "available", locationRevision: 1 };
        return okJson(project);
      }
      return okJson({ ...registry, projects: [project] });
    });
    expect(await screen.findByText("Filesystem ID changed")).toBeVisible();
    expect(screen.queryByText("Checkout replaced")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: `Verify checkout for ${alpha.name}` }));
    const dialog = within(await screen.findByRole("dialog", { name: `Verify ${alpha.name}` }));
    expect(dialog.getByText(alpha.root)).toBeVisible();
    expect(dialog.queryByRole("textbox")).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
    fireEvent.click(dialog.getByRole("button", { name: "Verify checkout" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.queryByText("Filesystem ID changed")).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST").map(([path, init]) =>
      [path, JSON.parse(String(init?.body))])).toEqual([
      [`/api/projects/${alpha.id}/relink`, { root: alpha.root, deviceChangeReview }],
    ]);
  });

  it("shows one muted line and the Add button when nothing is registered", async () => {
    renderSettings(async () => okJson({ ...registry, projects: [] }));
    expect(await screen.findByText("No projects registered yet.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Add project" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: /^Edit/ })).not.toBeInTheDocument();
  });

  it("registers a checkout from the Add project dialog and stays on Settings", async () => {
    let projects: typeof registry.projects = [];
    const { fetchMock } = renderSettings(async (_path, init) => {
      if (init?.method === "POST") {
        projects = [alpha];
        return okJson(alpha, { status: 201 });
      }
      return okJson({ ...registry, projects });
    });
    fireEvent.click(await screen.findByRole("button", { name: "Add project" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Add project" }));
    fireEvent.change(dialog.getByRole("textbox", { name: "Project name" }), { target: { value: alpha.name } });
    fireEvent.change(dialog.getByRole("textbox", { name: "Checkout path" }), { target: { value: alpha.root } });
    fireEvent.click(dialog.getByRole("checkbox", { name: "Claude Code" }));
    fireEvent.click(dialog.getByRole("button", { name: "Register project" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await screen.findByText(alpha.root)).toBeVisible();
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST").map(([path, init]) =>
      [path, JSON.parse(String(init?.body))])).toEqual([["/api/projects", { name: alpha.name, root: alpha.root, enabledHarnesses: ["claude"] }]]);
    await waitFor(() => expect(screen.getByRole("button", { name: "Add project" })).toHaveFocus());
  });

  it("confirms before unregistering and sends only the selected project", async () => {
    let projects = registry.projects;
    const { fetchMock } = renderSettings(async (path, init) => {
      if (init?.method === "DELETE") {
        projects = projects.filter(({ id }) => `/api/projects/${id}` !== path);
        return okJson(null);
      }
      return okJson({ ...registry, projects });
    });
    fireEvent.click(await screen.findByRole("button", { name: `Unregister ${alpha.name}` }));
    const dialog = within(await screen.findByRole("dialog", { name: `Unregister ${alpha.name}?` }));
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false);
    fireEvent.click(dialog.getByRole("button", { name: "Unregister" }));
    await waitFor(() => expect(screen.queryByText(alpha.root)).not.toBeInTheDocument());
    expect(screen.getByText(beta.root)).toBeVisible();
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "DELETE").map(([path]) => path))
      .toEqual([`/api/projects/${alpha.id}`]);
  });

  it("shows the two asset switches but not preference copies, even when preference copies are on", async () => {
    const { fetchMock } = renderSettings(async () => okJson(registry));
    const writes = within(await screen.findByRole("group", { name: "Project writes" }));
    expect(await writes.findByRole("switch", { name: "Allow project asset changes" })).not.toBeChecked();
    const imports = rowOf(writes.getByText("Imports to User"));
    expect(imports.getByText("Restart required")).toBeVisible();
    expect(imports.getByRole("switch", { name: "Imports to User" })).not.toBeChecked();
    expect(writes.getAllByRole("switch")).toHaveLength(2);
    expect(writes.queryByText("Preference copies")).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.every(([, init]) => (init?.method ?? "GET") === "GET")).toBe(true);
  });

  it("persists only asset changes and refreshes the project registry", async () => {
    let enabled = false;
    const { fetchMock, queryClient } = renderSettings(async (path, init) => {
      if (path === "/api/projects/write-settings/asset-changes" && init?.method === "PUT") {
        ({ enabled } = JSON.parse(String(init.body)));
        return okJson(settings());
      }
      return okJson({ ...registry, transferWritesAvailable: enabled });
    }, "/settings#projects", settings);
    function settings() {
      return { ...writeSettings, transfers: { configured: enabled, available: enabled, reason: enabled ? "available" : "disabled" } };
    }
    const toggle = await screen.findByRole("switch", { name: "Allow project asset changes" });
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toBeChecked());
    await waitFor(() => expect(queryClient.getQueryData(projectKeys.registry)).toMatchObject({ transferWritesAvailable: true }));
    expect(screen.getByRole("switch", { name: "Imports to User" })).not.toBeChecked();
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).not.toBeChecked());
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "PUT").map(([path, init]) =>
      [path, JSON.parse(String(init?.body))])).toEqual([true, false].map((value) =>
        ["/api/projects/write-settings/asset-changes", { enabled: value }]));
  });

  it("toggles only imports and refreshes the project capability without a restart", async () => {
    let enabled = false;
    let fail = true;
    const { fetchMock, queryClient } = renderSettings(async (path, init) => {
      if (path === "/api/projects/write-settings/user-imports" && init?.method === "PUT") {
        if (fail) return errorJson("Could not save setting", { status: 503 });
        ({ enabled } = JSON.parse(String(init.body)));
        return okJson(settings());
      }
      return okJson({ ...registry, userImportWritesAvailable: enabled });
    }, "/settings#projects", settings);
    function settings() {
      return { ...writeSettings, userImports: { configured: enabled, available: enabled, reason: enabled ? "available" : "disabled" } };
    }

    const toggle = await screen.findByRole("switch", { name: "Imports to User" });
    expect(toggle).not.toBeChecked();
    fireEvent.click(toggle);
    expect(await screen.findByText("Could not save setting")).toBeVisible();
    expect(toggle).not.toBeChecked();
    fail = false;
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toBeChecked());
    await waitFor(() => expect(queryClient.getQueryData(projectKeys.registry)).toMatchObject({ userImportWritesAvailable: true }));
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).not.toBeChecked());
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "PUT").map(([path, init]) =>
      [path, JSON.parse(String(init?.body))])).toEqual([true, true, false].map((value) =>
        ["/api/projects/write-settings/user-imports", { enabled: value }]));
  });

  it("keeps project management available when an older server lacks write settings", async () => {
    vi.stubGlobal("fetch", vi.fn<FetchHandler>(async (path) =>
      path === "/api/projects" ? okJson(registry) : errorJson("Not found", { status: 404 })));
    renderWithAppProviders(<ProjectsSettingsSection />);
    expect(await screen.findByText("Project write settings are unavailable in this version of HAM.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Add project" })).toBeEnabled();
  });

  it("explains remote access without offering registry changes", async () => {
    const { fetchMock } = renderSettings(async () => errorJson("Local access required.", { status: 403 }));
    expect(await screen.findByText("Projects are available only when connected locally.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Add project" })).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.map(([path]) => path)).toEqual(["/api/projects"]);
  });

  it("redirects the old /settings/projects page to the Projects section of Settings", async () => {
    function SettingsProbe() {
      const location = useLocation();
      return <p>{`at ${location.pathname}${location.hash}`}</p>;
    }
    renderWithAppProviders(
      <Routes>
        {getProjectRouteElements()}
        <Route path="/settings" element={<SettingsProbe />} />
      </Routes>,
      { route: LEGACY_PROJECT_SETTINGS_PATH },
    );
    expect(await screen.findByText("at /settings#projects")).toBeVisible();
  });

  it("redirects /settings/projects?add=1 to Settings and opens the Add project dialog", async () => {
    function SettingsProbe() {
      const location = useLocation();
      return <><p>{`at ${location.pathname}${location.search}${location.hash}`}</p><ProjectsSettingsSection /></>;
    }
    vi.stubGlobal("fetch", vi.fn<FetchHandler>(async (path) => {
      if (path === "/api/projects/write-settings") return okJson(writeSettings);
      if (String(path).endsWith("/recovery")) return recoveryResponse();
      return okJson(registry);
    }));
    renderWithAppProviders(
      <Routes>
        {getProjectRouteElements()}
        <Route path="/settings" element={<SettingsProbe />} />
      </Routes>,
      { route: `${LEGACY_PROJECT_SETTINGS_PATH}?add=1` },
    );
    expect(await screen.findByText("at /settings?add=1#projects")).toBeVisible();
    const dialog = within(await screen.findByRole("dialog", { name: "Add project" }));
    fireEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText(/^at \/settings(?!\?add)/)).toBeVisible();
  });

  it("sends old project workspace links to the family page", async () => {
    renderWithAppProviders(
      <Routes>
        {getProjectRouteElements()}
        <Route path="/agents" element={<p>agents page</p>} />
      </Routes>,
      { route: `/projects/${alpha.id}/agents/claude` },
    );
    expect(await screen.findByText("agents page")).toBeVisible();
  });

  it("relinks a missing checkout without changing its ID and refreshes only the affected checkout", async () => {
    const newRoot = "/moved/original-checkout";
    let records: typeof registry.projects = [{ ...alpha, rootStatus: "missing" }, { ...beta, rootStatus: "replaced" }];
    const { queryClient, fetchMock } = renderSettings(async (path, init) => {
      if (path === `/api/projects/${alpha.id}/relink` && init?.method === "POST") {
        const saved = { ...alpha, root: newRoot, locationRevision: 1 };
        records = [saved, records[1]];
        return okJson(saved);
      }
      return okJson({ ...registry, projects: records });
    });
    queryClient.setQueryData(inventoryKey(alpha.id), ["alpha"]);
    queryClient.setQueryData(inventoryKey(beta.id), ["beta"]);
    queryClient.setQueryData(["user", "skills"], ["user"]);

    const trigger = await screen.findByRole("button", { name: `Relink ${alpha.name}` });
    expect(screen.getByText("Checkout missing")).toBeVisible();
    expect(screen.getByRole("button", { name: `Relink ${beta.name}` })).toBeVisible();
    fireEvent.click(trigger);
    const dialog = within(await screen.findByRole("dialog", { name: `Relink ${alpha.name}` }));
    expect(dialog.getByRole("button", { name: "Relink checkout" })).toBeDisabled();
    fireEvent.change(dialog.getByRole("textbox", { name: "New checkout path" }), { target: { value: newRoot } });
    fireEvent.click(dialog.getByRole("button", { name: "Relink checkout" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText(newRoot)).toBeVisible();
    expect(screen.queryByRole("button", { name: `Relink ${alpha.name}` })).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Add project" })).toHaveFocus());
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST").map(([path, init]) =>
      [path, JSON.parse(String(init?.body))])).toEqual([[`/api/projects/${alpha.id}/relink`, { root: newRoot }]]);
    expect(queryClient.getQueryState(inventoryKey(alpha.id))?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(inventoryKey(beta.id))?.isInvalidated).toBe(false);
    expect(queryClient.getQueryState(["user", "skills"])?.isInvalidated).toBe(false);
  });

  it("explains an unrelated checkout and preserves the path and registration on relink failure", async () => {
    renderSettings(async (_path, init) => init?.method === "POST"
      ? errorJson("Select the original Git checkout at its new location.", { status: 409 })
      : okJson({ ...registry, projects: [{ ...alpha, rootStatus: "replaced" }] }));
    const trigger = await screen.findByRole("button", { name: `Relink ${alpha.name}` });
    fireEvent.click(trigger);
    const dialog = within(await screen.findByRole("dialog", { name: `Relink ${alpha.name}` }));
    const path = dialog.getByRole("textbox", { name: "New checkout path" });
    fireEvent.change(path, { target: { value: "/different/clone" } });
    fireEvent.click(dialog.getByRole("button", { name: "Relink checkout" }));
    expect(await dialog.findByRole("alert")).toHaveTextContent("Select the original Git checkout");
    expect(path).toHaveValue("/different/clone");
    expect(dialog.getByText(/For a different clone or worktree, use Add project/)).toBeVisible();
    fireEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(screen.getByText(alpha.root)).toBeVisible();
  });
});

describe("project recovery panel", () => {
  it("requires confirmation of a specific transaction and invalidates only its checkout", async () => {
    const client = createTestQueryClient();
    const registryKey = projectKeys.registry;
    const editKey = [...projectKeys.checkout(alpha.id), "edit", "claude", "skills", "example"];
    client.setQueryData(registryKey, registry);
    client.setQueryData(editKey, ["edit"]);
    client.setQueryData(inventoryKey(alpha.id), ["alpha"]);
    client.setQueryData(inventoryKey(beta.id), ["beta"]);
    client.setQueryData(["user", "skills"], ["user"]);
    let confirmed = false;
    const fetchMock = vi.fn<FetchHandler>(async (_path, init) => {
      if (init?.method === "POST") {
        confirmed = true;
        return okJson(null, { status: 204 });
      }
      return confirmed ? recoveryResponse() : recoveryResponse(transaction);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderWithAppProviders(<ProjectRecoveryPanel project={alpha} />, { queryClient: client });

    const review = await screen.findByRole("button", { name: `Review recovery for ${transaction.transactionId}` });
    fireEvent.click(review);
    let dialog = within(await screen.findByRole("dialog", { name: `Confirm recovery for ${alpha.name}?` }));
    expect(dialog.getByText(alpha.root)).toBeVisible();
    expect(dialog.getByText(transaction.relativePaths[0])).toBeVisible();
    fireEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(review).toHaveFocus();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);

    fireEvent.click(review);
    dialog = within(await screen.findByRole("dialog", { name: `Confirm recovery for ${alpha.name}?` }));
    fireEvent.click(dialog.getByRole("button", { name: "Confirm recovery" }));
    expect(await screen.findByText("Recovery confirmed.")).toBeVisible();
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST").map(([path, init]) =>
      [path, JSON.parse(String(init?.body))])).toEqual([[`${recoveryPath(alpha.id)}/${transaction.transactionId}/confirm`, { confirmed: true }]]);
    expect(client.getQueryState(inventoryKey(alpha.id))?.isInvalidated).toBe(true);
    for (const key of [registryKey, editKey, inventoryKey(beta.id), ["user", "skills"]]) {
      expect(client.getQueryState(key)?.isInvalidated).toBe(false);
    }
  });

  it("shows actionable manual guidance and removes confirmation after a conflict", async () => {
    let conflict = false;
    const fetchMock = vi.fn<FetchHandler>(async (_path, init) => {
      if (init?.method === "POST") {
        conflict = true;
        return errorJson("The files changed after review.", { status: 409 });
      }
      return conflict ? recoveryResponse(manual) : recoveryResponse(transaction);
    });
    vi.stubGlobal("fetch", fetchMock);
    renderWithAppProviders(<ProjectRecoveryPanel project={alpha} />);
    fireEvent.click(await screen.findByRole("button", { name: /^Review recovery/ }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm recovery" }));
    expect(await screen.findByText(/Manual recovery required/)).toBeVisible();
    expect(screen.getByText(manual.guidance)).toBeVisible();
    expect(screen.getByText(retainedPath)).toBeVisible();
    expect(screen.getByRole("alert")).toHaveTextContent("The files changed after review");
    expect(screen.queryByRole("button", { name: /review recovery|confirm recovery|delete|replay/i })).not.toBeInTheDocument();
  });

  it.each([
    ["project_asset_edit", "Project asset edit", "confirmable"],
    ["future_operation", "Interrupted change", "manual"],
  ] as const)("labels %s and keeps its recovery status and guidance", async (purpose, label, status) => {
    vi.stubGlobal("fetch", vi.fn<FetchHandler>(async () => recoveryResponse({ ...manual, purpose, status })));
    renderWithAppProviders(<ProjectRecoveryPanel project={alpha} />);
    expect(await screen.findByText(label)).toBeVisible();
    expect(screen.getByText(manual.guidance)).toBeVisible();
    const review = screen.queryByRole("button", { name: /^Review recovery/ });
    if (status === "confirmable") expect(review).toBeEnabled();
    else expect(review).not.toBeInTheDocument();
  });

  it.each([
    [401, "Authentication failed."],
    [403, "Projects are available only when connected locally."],
    [404, "Recovery status is unavailable."],
  ] as const)("fails closed when recovery GET returns %i", async (status, message) => {
    const fetchMock = vi.fn<FetchHandler>(async () => errorJson("Authentication failed.", { status }));
    vi.stubGlobal("fetch", fetchMock);
    renderWithAppProviders(<ProjectRecoveryPanel project={alpha} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.queryByRole("button", { name: /^Review recovery/ })).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.map(([, init]) => init?.method)).toEqual(["GET"]);
  });

  it("aborts a late read on project switch and discards a dialog when the checkout revision changes", async () => {
    let finish!: (response: Response) => void;
    const late = new Promise<Response>((resolve) => { finish = resolve; });
    const fetchMock = vi.fn<FetchHandler>(async (path) => path === recoveryPath(alpha.id) ? late : recoveryResponse(transaction));
    vi.stubGlobal("fetch", fetchMock);
    const { rerender, queryClient } = renderWithAppProviders(<ProjectRecoveryPanel project={alpha} />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    const originalSignal = fetchMock.mock.calls[0][1]?.signal;
    rerender(<ProjectRecoveryPanel project={beta} />);
    const button = await screen.findByRole("button", { name: /^Review recovery/ });
    expect(originalSignal?.aborted).toBe(true);
    await act(async () => finish(recoveryResponse(manual)));
    expect(screen.queryByText(manual.guidance)).not.toBeInTheDocument();
    expect(queryClient.getQueryData(projectRecoveryKey(beta))).toEqual({
      transactions: [transaction], guidance: null,
    });
    fireEvent.click(button);
    expect(await screen.findByRole("dialog", { name: `Confirm recovery for ${beta.name}?` })).toBeVisible();
    rerender(<ProjectRecoveryPanel project={{ ...beta, locationRevision: 1 }} />);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await screen.findByRole("button", { name: /^Review recovery/ })).toBeVisible();
    expect(fetchMock.mock.calls.every(([, init]) => init?.method === "GET")).toBe(true);
  });

  it("does not reload an abandoned checkout when its in-flight confirmation conflicts", async () => {
    let finish!: (response: Response) => void;
    const late = new Promise<Response>((resolve) => { finish = resolve; });
    const fetchMock = vi.fn<FetchHandler>(async (path, init) => {
      if (init?.method === "POST") return late;
      return path === recoveryPath(alpha.id) ? recoveryResponse(transaction) : recoveryResponse();
    });
    vi.stubGlobal("fetch", fetchMock);
    const { rerender, queryClient } = renderWithAppProviders(<ProjectRecoveryPanel project={alpha} showEmpty />);
    fireEvent.click(await screen.findByRole("button", { name: /^Review recovery/ }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm recovery" }));
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(true);
    rerender(<ProjectRecoveryPanel project={beta} showEmpty />);
    expect(await screen.findByText("No interrupted changes found.")).toBeVisible();
    await act(async () => finish(errorJson("The files changed after review.", { status: 409 })));
    expect(queryClient.getQueryState(projectRecoveryKey(alpha))?.isInvalidated).toBe(true);
    expect(fetchMock.mock.calls.filter(([path]) => path === recoveryPath(alpha.id))).toHaveLength(1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
