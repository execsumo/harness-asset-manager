import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import fixture from "../../../../tests/fixtures/projects/mock-responses.json";
import { errorJson, okJson } from "../../test/fetch";
import { createTestQueryClient, renderWithAppProviders } from "../../test/render";
import { projectSettingsDetailPath, type ProjectRecoveryTransaction } from "./lifecycle";
import { PROJECT_ADD_PATH, PROJECT_SETTINGS_PATH, projectKeys, projectWorkspacePath, type ProjectRegistry } from "./model";
import { ProjectRecoveryPanel } from "./ProjectRecoveryPanel";
import ProjectSettings from "./ProjectSettings";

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

function renderSettings(handler: FetchHandler, route = PROJECT_SETTINGS_PATH) {
  const fetchMock = vi.fn(async (path: RequestInfo | URL, init?: RequestInit) => {
    if (path === "/api/projects/write-settings") return okJson(writeSettings);
    return handler(path, init);
  });
  vi.stubGlobal("fetch", fetchMock);
  return { ...renderWithAppProviders(<ProjectSettings />, { route }), fetchMock };
}

afterEach(() => vi.unstubAllGlobals());

describe("project lifecycle settings", () => {
  it("opens the new checkout through the project workspace path after registration", async () => {
    const fetchMock = vi.fn<FetchHandler>(async (path, init) => {
      if (path === "/api/projects/write-settings") return okJson(writeSettings);
      if (init?.method === "POST") return okJson(alpha, { status: 201 });
      return okJson({ ...registry, projects: [] });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderWithAppProviders(
      <Routes>
        <Route path={PROJECT_SETTINGS_PATH} element={<ProjectSettings />} />
        <Route path={projectWorkspacePath(alpha.id, "skills")} element={<h1>New checkout workspace</h1>} />
      </Routes>,
      { route: PROJECT_ADD_PATH },
    );
    const dialog = within(await screen.findByRole("dialog", { name: "Add project" }));
    fireEvent.change(dialog.getByRole("textbox", { name: "Project name" }), { target: { value: alpha.name } });
    fireEvent.change(dialog.getByRole("textbox", { name: "Checkout path" }), { target: { value: alpha.root } });
    fireEvent.click(dialog.getByRole("button", { name: "Register project" }));
    expect(await screen.findByRole("heading", { name: "New checkout workspace" })).toBeVisible();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("opens direct project details with a legacy registry and explains device-local write controls", async () => {
    const { fetchMock } = renderSettings(async (path) =>
      path === recoveryPath(alpha.id) ? recoveryResponse() : okJson(registry), projectSettingsDetailPath(alpha.id));

    expect(await screen.findByText("No interrupted changes found.")).toBeVisible();
    expect(screen.getByRole("button", { name: `Manage ${alpha.name}` })).toHaveAttribute("aria-expanded", "true");
    expect(screen.queryByRole("button", { name: /^Relink/ })).not.toBeInTheDocument();
    expect(screen.getByText("ham project-writes --enable-project-transfers")).toBeVisible();
    expect(screen.getByText(/Restart HAM on this machine to enable/)).toBeVisible();
    expect(screen.getByText("ham project-writes --disable-project-preference-copies")).toBeVisible();
    expect(fetchMock.mock.calls.every(([, init]) => init?.method === "GET")).toBe(true);
  });

  it("leaves unregistered and unauthorized direct links without lifecycle calls", async () => {
    const { fetchMock, unmount } = renderSettings(async () => okJson(registry), projectSettingsDetailPath("missing"));
    expect(await screen.findByText("Project not found.")).toBeVisible();
    expect(fetchMock.mock.calls.some(([path]) => String(path).endsWith("/recovery"))).toBe(false);
    unmount();

    const remote = renderSettings(async () => errorJson("Local access required.", { status: 403 }), projectSettingsDetailPath(alpha.id));
    expect(await screen.findByText("Projects are available only when connected locally.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Add project" })).not.toBeInTheDocument();
    expect(remote.fetchMock.mock.calls.map(([path]) => path)).toEqual(["/api/projects"]);
  });

  it("keeps project management available when an older server lacks write settings", async () => {
    vi.stubGlobal("fetch", vi.fn<FetchHandler>(async (path) =>
      path === "/api/projects" ? okJson(registry) : errorJson("Not found", { status: 404 })));
    renderWithAppProviders(<ProjectSettings />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Project write settings are unavailable");
    expect(screen.getByRole("button", { name: "Add project" })).toBeEnabled();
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
    expect(screen.getByRole("button", { name: `Relink ${beta.name}` })).toBeVisible();
    fireEvent.click(trigger);
    const dialog = within(await screen.findByRole("dialog", { name: `Relink ${alpha.name}` }));
    expect(dialog.getByRole("button", { name: "Relink checkout" })).toBeDisabled();
    fireEvent.change(dialog.getByRole("textbox", { name: "New checkout path" }), { target: { value: newRoot } });
    fireEvent.click(dialog.getByRole("button", { name: "Relink checkout" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByText(newRoot)).toBeVisible();
    expect(screen.queryByRole("button", { name: `Relink ${alpha.name}` })).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: `Manage ${alpha.name}` })).toHaveFocus());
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
    expect(queryClient.getQueryData([...projectKeys.checkout(beta.id), "recovery", 0])).toEqual({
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
    expect(queryClient.getQueryState([...projectKeys.checkout(alpha.id), "recovery", 0])?.isInvalidated).toBe(true);
    expect(fetchMock.mock.calls.filter(([path]) => path === recoveryPath(alpha.id))).toHaveLength(1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
