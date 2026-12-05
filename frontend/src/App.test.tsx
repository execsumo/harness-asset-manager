import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Link } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import projectFixtures from "../../tests/fixtures/projects/mock-responses.json";
import { createRouteFetchMock, errorJson, okJson, userStoreSnapshot } from "./test/fetch";
import { mcpInventoryEntry, mcpInventoryPayload } from "./test/fixtures/mcp";
import { skillsPayload } from "./test/fixtures/skills";
import { renderWithRouter, stubDesktopMatchMedia } from "./test/render";

const fetchMock = vi.fn();

function renderApp(initialRoute = "/") {
  return renderWithRouter(<App />, { route: initialRoute });
}

function stubEmptyApi() {
  fetchMock.mockImplementation(
    createRouteFetchMock(
      [
        { match: "/api/projects", response: projectFixtures.registry },
        { match: "/api/skills", response: skillsPayload() },
        { match: "/api/mcp/servers", response: mcpInventoryPayload() },
        { match: "/api/settings", response: settingsPayload() },
        { match: "/api/slash-commands", response: slashCommandsPayload() },
        {
          match: (url) =>
            url.startsWith("/api/marketplace/popular") ||
            url.startsWith("/api/marketplace/search") ||
            url.startsWith("/api/marketplace/clis/popular") ||
            url.startsWith("/api/marketplace/clis/search"),
          response: { items: [], nextOffset: null, hasMore: false },
        },
      ],
      () => okJson({}),
    ),
  );
}

function userSkillDetail(documentMarkdown: string) {
  return {
    skillRef: "shared:demo", name: "demo", description: "User demo", displayStatus: "Managed",
    actions: { canManage: false, canDelete: true, stopManagingHarnessLabels: [], deleteHarnessLabels: [] },
    harnessCells: [], locations: [],
    documentMarkdown, metadata: [{ key: "name", value: "demo" }, { key: "description", value: "User demo" }],
  };
}

function stubSkillWorkspace(routes: Parameters<typeof createRouteFetchMock>[0]) {
  const [projectA, projectB] = projectFixtures.registry.projects;
  fetchMock.mockImplementation(createRouteFetchMock([
    ...routes,
    { match: /^\/api\/projects\/[^/]+\/recovery$/, response: { transactions: [], guidance: null } },
    { match: /^\/api\/projects$/, response: { ...projectFixtures.registry, transferWritesAvailable: true } },
    { match: `/api/projects/${projectA.id}/inventory/claude/skills`, response: projectFixtures.pinnedInventory },
    { match: `/api/projects/${projectB.id}/inventory/claude/skills`, response: projectFixtures.changedInventory },
    { match: /^\/api\/skills(?:\?|$)/, response: skillsPayload({
      managed: 1,
      rows: [{
        skillRef: "shared:demo", name: "demo", description: "User demo", displayStatus: "Managed", archived: false,
        cells: [], actions: { canManage: false, canStopManaging: true, canDelete: true },
      }],
    }) },
    { match: /^\/api\/settings(?:\?|$)/, response: settingsPayload() },
    { match: /^\/api\/asset-tags\/(?:\?|$)/, response: { tags: [] } },
    { match: /^\/api\/health(?:\?|$)/, response: { homeDir: "/tmp/home" } },
    { match: /^\/api\/agents(?:\?|$)/, response: { entries: [], columns: [] } },
    { match: /^\/api\/slash-commands(?:\?|$)/, response: slashCommandsPayload() },
  ], () => okJson({})));
}

describe("App shell", () => {
  beforeEach(() => {
    stubDesktopMatchMedia();
    stubEmptyApi();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    window.localStorage.clear();
    document.documentElement.lang = "en";
    fetchMock.mockReset();
    vi.unstubAllGlobals();
  });

  it("renders the sidebar with primary nav groups", async () => {
    renderApp("/skills/use");
    await waitFor(() => expect(screen.getByLabelText(/primary navigation/i)).toBeInTheDocument());
    expect(screen.getByText("HarnessAM")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /^Overview$/i })).toBeInTheDocument();
    // "Skills" is ambiguous (family heading + Marketplace sub-link), so assert Agents.
    expect(screen.getByRole("link", { name: /Agents/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Slash Commands/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /MCP Servers/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Marketplace/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /^Settings$/i })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /^Activity$/i })).not.toBeInTheDocument();
  });

  it("redirects a legacy project route to the normal family page and reads User snapshots", async () => {
    const project = projectFixtures.registry.projects[0];
    const inventoryPath = `/api/projects/${project.id}/inventory/claude/skills`;
    const inventory = projectFixtures.pinnedInventory;
    const issue = { relativePath: ".claude/skills/bad name", reason: "Invalid project asset slug." };
    stubSkillWorkspace([
      { match: inventoryPath, response: { ...inventory, issues: [issue] } },
    ]);
    renderApp(`/projects/${project.id}/skills/claude`);
    expect(await screen.findByRole("heading", { name: "Skills" })).toBeVisible();
    expect(await screen.findByRole("button", { name: "Open Project demo in Claude Code" })).toBeVisible();
    expect(screen.getByRole("list", { name: "Inventory issues" })).toHaveTextContent(issue.reason);
    expect(screen.getByRole("link", { name: "Overview" })).toBeVisible();
    expect(screen.getByRole("link", { name: /MCP Servers/ })).toBeVisible();
    expect(within(screen.getByRole("group", { name: "Asset scope" })).getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Open User demo" })).toBeVisible();
    const requestsBeforeRefresh = fetchMock.mock.calls.filter(([url]) => url === "/api/projects").length;
    const refreshedSnapshots = ["/api/settings?snapshot=true", "/api/asset-tags/?snapshot=true"].map(
      (path) => ({ path, before: fetchMock.mock.calls.filter(([url]) => url === path).length }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => {
      expect(fetchMock.mock.calls.filter(([url]) => url === "/api/projects")).toHaveLength(requestsBeforeRefresh + 1);
      for (const { path, before } of refreshedSnapshots) {
        expect(fetchMock.mock.calls.filter(([url]) => url === path).length).toBeGreaterThan(before);
      }
    });
    expect(fetchMock.mock.calls.filter(([url]) => /^\/api\/(skills|agents|slash-commands|configs)(\/|\?|$)/.test(url))
      .every(([url]) => url.includes("snapshot=true"))).toBe(true);
    for (const path of ["/api/settings", "/api/asset-tags/", "/api/health"]) {
      const requests = fetchMock.mock.calls.filter(([url]) => url === path || url === `${path}?snapshot=true`);
      expect(requests.length).toBeGreaterThan(0);
      expect(requests.every(([url]) => url === `${path}?snapshot=true`)).toBe(true);
    }
    expect(fetchMock.mock.calls.some(([url]) => /^\/api\/(hooks|permissions|mcp\/servers)(\/|\?|$)/.test(url))).toBe(false);
  });

  it("starts auxiliary snapshots when entering a project with User reads in flight", async () => {
    const project = projectFixtures.registry.projects[0];
    const paths = ["/api/settings", "/api/asset-tags/", "/api/health"];
    let finishUserReads!: (response: Response) => void;
    const userReads = new Promise<Response>((resolve) => { finishUserReads = resolve; });
    stubSkillWorkspace([{ match: (url) => paths.includes(url), response: () => userReads }]);
    renderWithRouter(
      <>
        <Link to={`/skills?project=${project.id}&projectHarness=claude`}>Enter project</Link>
        <App />
      </>,
      { route: "/skills" },
    );
    try {
      await waitFor(() => {
        for (const path of paths) {
          expect(fetchMock.mock.calls.some(([url]) => url === path)).toBe(true);
          expect(fetchMock.mock.calls.some(([url]) => url === `${path}?snapshot=true`)).toBe(false);
        }
      });
      fireEvent.click(screen.getByRole("link", { name: "Enter project" }));
      await waitFor(() => {
        for (const path of paths) {
          expect(fetchMock.mock.calls.some(([url]) => url === `${path}?snapshot=true`)).toBe(true);
        }
      });
    } finally {
      await act(async () => finishUserReads(okJson(settingsPayload())));
    }
  });

  it.each(["Create Agent", "User agent detail"])("uses auxiliary snapshots only after opening %s in Project Agents", async (editor) => {
    const project = projectFixtures.registry.projects[0];
    const agent = { ref: "reviewer", name: "Reviewer", description: "Reviews changes" };
    const inventoryPath = `/api/projects/${project.id}/inventory/claude/agents`;
    const optionPaths = ["/api/mcp/servers", "/api/agents/hermes-options"];
    const optionRequests = () => fetchMock.mock.calls
      .map(([url]) => String(url))
      .filter((url) => optionPaths.some((path) => url.split("?")[0] === path));
    stubSkillWorkspace([
      { match: inventoryPath, response: { ...projectFixtures.pinnedInventory, family: "agents", items: [] } },
      { match: /^\/api\/agents\?(?:include_archived=true&)?snapshot=true$/, response: {
        columns: [], issues: [], entries: [{
          ...agent, kind: "managed", harnessPath: null, bindings: [], actions: { canAdopt: false, canDelete: true },
        }],
      } },
      { match: "/api/agents/reviewer?snapshot=true", response: {
        ...agent, prompt: "Review changes", tools: [], document: "---\nname: Reviewer\n---\nReview changes",
        storePath: "/tmp/store/agents/reviewer.md", harnesses: [], configuration: [], canDelete: true, canEdit: true,
      } },
      { match: /^\/api\/mcp\/servers(?:\?snapshot=true)?$/, response: mcpInventoryPayload() },
      { match: /^\/api\/agents\/hermes-options(?:\?snapshot=true)?$/, response: { providers: [] } },
    ]);
    renderApp(`/agents?project=${project.id}&scope=project`);
    const scopes = await screen.findByRole("group", { name: "Asset scope" });
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url === inventoryPath)).toBe(true));
    expect(within(scopes).getByRole("button", { name: "Project" })).toHaveAttribute("aria-pressed", "true");
    expect(optionRequests()).toEqual([]);

    fireEvent.click(within(scopes).getByRole("button", { name: "All" }));
    const openDetail = await screen.findByRole("button", { name: "Open User Reviewer" });
    expect(optionRequests()).toEqual([]);
    fireEvent.click(editor === "Create Agent" ? screen.getByRole("button", { name: "Add Agent" }) : openDetail);
    const snapshotPaths = optionPaths.map((path) => `${path}?snapshot=true`);
    await waitFor(() => expect(optionRequests().sort()).toEqual([...snapshotPaths].sort()));

    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Close" }));
    fireEvent.change(screen.getByRole("combobox", { name: "Workspace" }), { target: { value: "" } });
    fireEvent.click(screen.getByRole("button", { name: "Add Agent" }));
    await waitFor(() => expect(optionRequests().sort()).toEqual([...snapshotPaths, ...optionPaths].sort()));
  });

  it("edits same-slug User and Project skills with their own destinations and payloads", async () => {
    const { locator, pin } = projectFixtures.pinnedInventory.items[0];
    const editPath = `/api/projects/${locator.scope.projectId}/edit/claude/skills/demo`;
    const userPath = "/api/skills/shared%3Ademo";
    const projectPath = ".claude/skills/demo/SKILL.md";
    let userContent = "User source";
    let projectContent = "Project source";
    const write = vi.fn();
    stubSkillWorkspace([
      { match: editPath, response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === "PUT") {
          const request = JSON.parse(String(init.body));
          write(editPath, request);
          projectContent = request.content;
        }
        return { locator, relativePath: projectPath, content: projectContent, digest: pin.installedDigest };
      } },
      { match: userPath + "/document", response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
        const request = JSON.parse(String(init?.body));
        write(userPath + "/document", request, new Headers(init?.headers).get("X-HAM-User-Store-Revision"));
        userContent = request.body;
        return { ok: true };
      } },
      { match: (url) => url === userPath + "?snapshot=true", response: () => userStoreSnapshot(userSkillDetail(userContent), "reviewed-user-store") },
    ]);
    renderApp(`/skills?project=${locator.scope.projectId}&projectHarness=claude`);
    const user = await screen.findByRole("button", { name: "Open User demo" });
    const project = await screen.findByRole("button", { name: "Open Project demo in Claude Code" });
    expect(user.closest("tr")).toHaveTextContent("User");
    expect(project.closest("tr")).toHaveTextContent("Project");
    fireEvent.click(user);
    const userBody = await screen.findByRole("textbox", { name: "Body (SKILL.md)" });
    expect(userBody).toHaveValue("User source");
    expect(screen.getByText("Destination: User")).toBeVisible();
    fireEvent.change(userBody, { target: { value: "Edited User" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(write).toHaveBeenNthCalledWith(1, userPath + "/document", expect.objectContaining({ body: "Edited User" }), "reviewed-user-store"));
    expect(projectContent).toBe("Project source");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Close skill details" }));
    project.focus();
    expect(project).toHaveFocus();
    fireEvent.click(project);
    const projectBody = await screen.findByRole("textbox", { name: "Source" });
    expect(projectBody).toHaveValue("Project source");
    fireEvent.change(projectBody, { target: { value: "Edited Project" } });
    fireEvent.click(screen.getByRole("button", { name: "Review Project changes" }));
    const review = within(screen.getByRole("dialog", { name: "Save Project file?" }));
    expect(review.getByText(`/example/project-a/${projectPath}`)).toBeVisible();
    expect(review.getByLabelText("Proposed source")).toHaveTextContent("Edited Project");
    expect(write).toHaveBeenCalledTimes(1);
    fireEvent.click(review.getByRole("button", { name: "Save to Project" }));
    await waitFor(() => expect(write).toHaveBeenNthCalledWith(2, editPath, {
      content: "Edited Project", expectedDigest: pin.installedDigest,
    }));
    expect(userContent).toBe("Edited User");
    expect(await screen.findByText("Project file saved.")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Close detail view" }));
    await waitFor(() => expect(project).toHaveFocus());
  });

  it("keeps Project B's same-slug editor and filters isolated after Project A's save finishes", async () => {
    const [projectA, projectB] = projectFixtures.registry.projects;
    const assetA = projectFixtures.pinnedInventory.items[0];
    const assetB = projectFixtures.changedInventory.items[0];
    const endpoint = (id: string) => `/api/projects/${id}/edit/claude/skills/demo`;
    let finishA!: () => void;
    let requestsA = 0;
    let requestsB = 0;
    stubSkillWorkspace([
      { match: endpoint(projectA.id), response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
        const data = { locator: assetA.locator, content: "Project A", relativePath: ".claude/skills/demo/SKILL.md", digest: assetA.pin.installedDigest };
        if (init?.method !== "PUT") {
          requestsA++;
          return data;
        }
        return new Promise((resolve) => { finishA = () => resolve({ ...data, content: "Updated A" }); });
      } },
      { match: endpoint(projectB.id), response: () => {
        requestsB++;
        return { locator: assetB.locator, content: "Project B", relativePath: ".claude/skills/demo/SKILL.md", digest: assetB.pin.installedDigest };
      } },
    ]);
    renderApp(`/skills?project=${projectA.id}&projectHarness=claude`);
    const workspace = await screen.findByRole("combobox", { name: "Workspace" });
    fireEvent.change(await screen.findByRole("searchbox"), { target: { value: "demo" } });
    fireEvent.click(await screen.findByRole("button", { name: "Open Project demo in Claude Code" }));
    fireEvent.change(await screen.findByRole("textbox", { name: "Source" }), { target: { value: "Updated A" } });
    fireEvent.click(screen.getByRole("button", { name: "Review Project changes" }));
    fireEvent.click(screen.getByRole("button", { name: "Save to Project" }));
    await waitFor(() => expect(finishA).toEqual(expect.any(Function)));

    fireEvent.change(workspace, { target: { value: projectB.id } });
    expect(await screen.findByRole("heading", { name: "Skills" })).toBeVisible();
    expect(screen.getByRole("searchbox")).toHaveValue("demo");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "Open Project demo in Claude Code" }));
    const sourceB = await screen.findByRole("textbox", { name: "Source" });
    expect(sourceB).toHaveValue("Project B");
    fireEvent.change(sourceB, { target: { value: "Unsaved B" } });
    await act(async () => finishA());
    expect(sourceB).toHaveValue("Unsaved B");
    expect(screen.queryByText("Project file saved.")).not.toBeInTheDocument();
    expect(requestsA).toBe(1);
    expect(requestsB).toBe(1);
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "PUT").map(([path]) => path)).toEqual([endpoint(projectA.id)]);
  });

  it("keeps the User editor available when Project inventory is denied", async () => {
    const project = projectFixtures.registry.projects[0];
    stubSkillWorkspace([
      { match: `/api/projects/${project.id}/inventory/claude/skills`, response: errorJson("Local only", { status: 403 }) },
      { match: "/api/skills/shared%3Ademo?snapshot=true", response: userSkillDetail("User source") },
    ]);
    renderApp(`/skills?project=${project.id}&projectHarness=claude`);
    expect(await screen.findByText("Projects are available only when connected locally.")).toBeVisible();
    fireEvent.click(await screen.findByRole("button", { name: "Open User demo" }));
    expect(await screen.findByRole("textbox", { name: "Body (SKILL.md)" })).toHaveValue("User source");
  });

  it("refuses a User skill draft opened without a revision even after a refetch adds one", async () => {
    const project = projectFixtures.registry.projects[0];
    const path = "/api/skills/shared%3Ademo";
    let hasRevision = false;
    let laterReads = 0;
    const write = vi.fn();
    stubSkillWorkspace([
      { match: (url) => url === path + "?snapshot=true", response: () => {
        if (!hasRevision) return okJson({ ...userSkillDetail("Original source"), userStoreRevision: "body-is-not-a-header" });
        laterReads++;
        return userStoreSnapshot(userSkillDetail("Replacement source"), "replacement-store");
      } },
      { match: path + "/document", response: () => { write(); return { ok: true }; } },
    ]);
    renderApp(`/skills?project=${project.id}&projectHarness=claude`);
    fireEvent.click(await screen.findByRole("button", { name: "Open User demo" }));
    fireEvent.click(await screen.findByRole("button", { name: "Raw YAML" }));
    const yaml = screen.getByRole("textbox", { name: "Raw frontmatter YAML" });
    const draft = "name: demo\ndescription: Unreviewed draft";
    fireEvent.change(yaml, { target: { value: draft } });
    hasRevision = true;
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/The User store revision is unavailable.*reopen this User detail/)).toBeVisible();
    expect(laterReads).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(laterReads).toBeGreaterThan(1));
    expect(await screen.findByText(/The User store revision is unavailable/)).toBeVisible();
    expect(yaml).toHaveValue(draft);
    expect(write).not.toHaveBeenCalled();
  });

  it("starts a fresh User skill draft after switching scope and relocating through Settings", async () => {
    const project = projectFixtures.registry.projects[0];
    const path = "/api/skills/shared%3Ademo";
    let storeRevision = "original-store";
    let content = "Original store skill";
    const write = vi.fn();
    stubSkillWorkspace([
      { match: (url) => url === path + "?snapshot=true", response: () => userStoreSnapshot(userSkillDetail(content), storeRevision) },
      { match: path + "/document", response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
        content = JSON.parse(String(init?.body)).body;
        write(new Headers(init?.headers).get("X-HAM-User-Store-Revision"), content);
        return okJson({ ok: true });
      } },
      { match: "/api/settings/store", response: () => {
        storeRevision = "replacement-store";
        content = "Replacement store skill";
        return okJson({ mode: "use", storeDir: "/replacement", bootstrapLinkableCount: 0 });
      } },
    ]);
    renderApp(`/skills?project=${project.id}&projectHarness=claude`);
    const scope = await screen.findByRole("group", { name: "Asset scope" });
    const projectOnly = within(scope).getByRole("button", { name: "Project" });
    fireEvent.click(await screen.findByRole("button", { name: "Open User demo" }));
    fireEvent.change(await screen.findByRole("textbox", { name: "Body (SKILL.md)" }), { target: { value: "Old store draft" } });
    fireEvent.click(projectOnly);
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "Body (SKILL.md)" })).not.toBeInTheDocument());
    expect(write).not.toHaveBeenCalled();
    const settings = screen.getByRole("link", { name: "Settings" });
    expect(settings).toHaveAttribute("href", `/settings?project=${project.id}`);
    fireEvent.click(settings);
    fireEvent.click(await screen.findByRole("button", { name: "Change location" }));
    fireEvent.click(screen.getByRole("radio", { name: /Switch to an existing store/ }));
    fireEvent.change(screen.getByRole("textbox", { name: "Store directory" }), { target: { value: "/replacement" } });
    fireEvent.click(screen.getByRole("button", { name: "Switch store" }));
    expect(await screen.findByText("Switched store to /replacement.")).toBeVisible();

    const skillsLink = screen.getAllByRole("link", { name: /^Skills/ })
      .find((link) => link.getAttribute("href") === `/skills?project=${project.id}`);
    expect(skillsLink).toBeDefined();
    fireEvent.click(skillsLink!);
    fireEvent.click(await screen.findByRole("button", { name: "Open User demo" }));
    const reopened = await screen.findByRole("textbox", { name: "Body (SKILL.md)" });
    await waitFor(() => expect(reopened).toHaveValue("Replacement store skill"));
    fireEvent.change(reopened, { target: { value: "Replacement store draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(write.mock.calls).toEqual([["replacement-store", "Replacement store draft"]]));
  });

  it("writes only reviewed allowlisted Project preferences and binds creation to the checkout revision", async () => {
    const project = projectFixtures.registry.projects[0];
    const path = `/api/projects/${project.id}/edit/claude/configs`;
    const write = vi.fn();
    const updates = { spinnerTipsEnabled: false };
    let created = false;
    stubSkillWorkspace([
      { match: /^\/api\/projects$/, response: {
        ...projectFixtures.registry, preferenceCopyWritesAvailable: true,
        projects: [{ ...project, locationRevision: 7 }],
      } },
      { match: `/api/projects/${project.id}/inventory/claude/configs`, response: {
        scope: { kind: "project", projectId: project.id }, harness: "claude", family: "configs",
        values: {}, recoveryRequired: false,
      } },
      { match: path, response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === "PUT") {
          write(JSON.parse(String(init.body)));
          created = true;
        }
        return created
          ? { values: updates, digest: projectFixtures.pinnedInventory.items[0].pin.installedDigest }
          : { values: {}, digest: null };
      } },
    ]);
    renderApp(`/configs?project=${project.id}`);
    fireEvent.click(await screen.findByRole("button", { name: "Open Project Claude Code preferences" }));
    const spinner = await screen.findByRole("combobox", { name: "spinnerTipsEnabled" });
    const review = screen.getByRole("button", { name: "Review Project preferences" });
    expect(review).toBeDisabled();
    fireEvent.change(spinner, { target: { value: "false" } });
    fireEvent.click(review);
    const confirm = within(screen.getByRole("dialog", { name: "Save Project preferences?" }));
    expect(confirm.getByText("/example/project-a/.claude/settings.json")).toBeVisible();
    expect(confirm.getByText("spinnerTipsEnabled")).toBeVisible();
    expect(confirm.queryByText("showTurnDuration")).not.toBeInTheDocument();
    expect(write).not.toHaveBeenCalled();
    fireEvent.click(confirm.getByRole("button", { name: "Save to Project" }));
    await waitFor(() => expect(write).toHaveBeenCalledExactlyOnceWith({
      values: updates, expectedDigest: null, expectedLocationRevision: 7,
    }));
    expect(await screen.findByText("Project preferences saved.")).toBeVisible();
  });

  it.each([
    ["agents", "agents", ".claude/agents/demo.md"],
    ["slash-commands", "slash_commands", ".claude/commands/demo.md"],
  ])("opens and saves Project %s from the canonical family page", async (route, family, relativePath) => {
    const project = projectFixtures.registry.projects[0];
    const asset = projectFixtures.pinnedInventory.items[0];
    const locator = { ...asset.locator, family };
    const editPath = `/api/projects/${project.id}/edit/claude/${family}/demo`;
    const write = vi.fn();
    let content = "Original Markdown";
    stubSkillWorkspace([
      { match: `/api/projects/${project.id}/inventory/claude/${family}`, response: {
        ...projectFixtures.pinnedInventory, family, items: [{ ...asset, locator, relativePath }],
      } },
      { match: editPath, response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === "PUT") {
          const request = JSON.parse(String(init.body));
          write(request);
          content = request.content;
        }
        return { locator, relativePath, content, digest: asset.pin.installedDigest };
      } },
    ]);
    renderApp(`/${route}?project=${project.id}&q=demo`);
    fireEvent.click(await screen.findByRole("button", { name: "Open Project demo in Claude Code" }));
    const source = await screen.findByRole("textbox", { name: "Source" });
    expect(source).toHaveValue("Original Markdown");
    fireEvent.change(source, { target: { value: "Updated Markdown" } });
    fireEvent.click(screen.getByRole("button", { name: "Review Project changes" }));
    const review = within(screen.getByRole("dialog", { name: "Save Project file?" }));
    expect(review.getByText(`/example/project-a/${relativePath}`)).toBeVisible();
    fireEvent.click(review.getByRole("button", { name: "Save to Project" }));
    await waitFor(() => expect(write).toHaveBeenCalledExactlyOnceWith({
      content: "Updated Markdown", expectedDigest: asset.pin.installedDigest,
    }));
    expect(await screen.findByText("Project file saved.")).toBeVisible();
  });

  it("sends the captured checkout revision for a new Project asset and requires a fresh review after conflict", async () => {
    const project = projectFixtures.registry.projects[0];
    const write = vi.fn();
    stubSkillWorkspace([
      { match: /^\/api\/projects$/, response: {
        ...projectFixtures.registry, transferWritesAvailable: true, projects: [{ ...project, locationRevision: 8 }],
      } },
      { match: `/api/projects/${project.id}/edit/claude/skills/new-demo`, response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
        write(JSON.parse(String(init?.body)));
        return errorJson("The checkout moved.", { status: 409 });
      } },
    ]);
    renderApp(`/skills?project=${project.id}&projectHarness=claude`);
    fireEvent.click(await screen.findByRole("button", { name: "New Project skill · Claude Code" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Slug" }), { target: { value: "new-demo" } });
    fireEvent.click(screen.getByRole("button", { name: "Edit skills source" }));
    const content = "Required skill content";
    fireEvent.change(screen.getByRole("textbox", { name: "Source" }), { target: { value: content } });
    fireEvent.click(screen.getByRole("button", { name: "Review Project creation" }));
    const confirm = within(screen.getByRole("dialog", { name: "Create Project file?" }));
    expect(confirm.getByText("/example/project-a/.claude/skills/new-demo/SKILL.md")).toBeVisible();
    expect(write).not.toHaveBeenCalled();
    fireEvent.click(confirm.getByRole("button", { name: "Create in Project" }));
    expect(await confirm.findByRole("alert")).toHaveTextContent("Open a fresh review for this destination.");
    expect(write).toHaveBeenCalledExactlyOnceWith({ content, expectedDigest: null, expectedLocationRevision: 8 });
    expect(confirm.getByRole("button", { name: "Create in Project" })).toBeDisabled();
  });

  it("renders right-aligned section counts for skills and MCP servers", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/skills") {
        return okJson(skillsPayload({ managed: 10, unmanaged: 3 }));
      }
      if (url === "/api/mcp/servers") {
        return okJson(
          mcpInventoryPayload([
            mcpInventoryEntry({ name: "exa", kind: "managed" }),
            mcpInventoryEntry({ name: "context7", kind: "managed" }),
            mcpInventoryEntry({ name: "firecrawl", kind: "unmanaged" }),
          ]),
        );
      }
      if (url === "/api/settings") {
        return okJson(settingsPayload());
      }
      if (url === "/api/slash-commands") {
        return okJson(slashCommandsPayload({ count: 4, reviewCount: 2 }));
      }
      return okJson({});
    });

    renderApp("/settings");

    await waitFor(() => {
      expect(screen.getByRole("link", { name: "Skills 13" })).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Slash Commands 6" })).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "MCP Servers 3" })).toBeInTheDocument();
    });
    // Family headings link straight to the unified page; there are no nested
    // child links anymore.
    expect(screen.queryByRole("link", { name: "In use 10" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "In use 2" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Marketplace" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Skills" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "MCP" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "CLIs" })).toBeInTheDocument();
  });

  it("omits sidebar counts before query data resolves", () => {
    fetchMock.mockImplementation(
      () => new Promise<Response>(() => {
        // Keep the query pending so the sidebar renders its unloaded state.
      }),
    );

    renderApp("/settings");

    // "Skills" is ambiguous here (family heading + Marketplace sub-link share the
    // name), so assert the unambiguous family headings instead.
    expect(screen.getByRole("link", { name: /Agents/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Slash Commands" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "MCP Servers" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Marketplace" })).toBeInTheDocument();
  });

  it.each([
    ["/overview", "Overview"],
    ["/skills/use", "Skills"],
    ["/skills/review", "Skills to review"],
    ["/slash-commands", "Slash Commands"],
    ["/slash-commands/use", "Slash Commands"],
    ["/slash-commands/review", "Slash commands to review"],
    ["/mcp", "MCP Servers"],
    ["/mcp/use", "MCP Servers"],
    ["/mcp/review", "MCP Servers"],
    ["/marketplace/skills", "Marketplace"],
    ["/marketplace/clis", "Marketplace"],
    ["/settings", "Settings"],
  ])("renders the expected page heading for %s", async (route, heading) => {
    renderApp(route);
    await screen.findByRole("heading", { name: heading }, { timeout: 10000 });
  });

  it.each([
    ["/skills/managed", "Skills"],
    ["/skills/unmanaged", "Skills to review"],
    ["/mcp/managed", "MCP Servers"],
    ["/mcp/unmanaged", "MCP Servers"],
  ])("redirects compatibility route %s to the new concept route", async (route, heading) => {
    renderApp(route);
    await screen.findByRole("heading", { name: heading }, { timeout: 10000 });
  });

  it("shows the preview-only note only on the CLI marketplace tab", async () => {
    const note = "Preview only · Harness Asset Manager does not install or manage CLIs";

    const cliView = renderApp("/marketplace/clis");
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Marketplace" })).toBeInTheDocument(),
    );
    const previewNote = screen.getByText(note);
    expect(previewNote).toBeInTheDocument();
    expect(previewNote.closest(".page-header")).toBeInTheDocument();
    cliView.unmount();

    renderApp("/marketplace/skills");
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Marketplace" })).toBeInTheDocument(),
    );
    expect(screen.queryByText(note)).not.toBeInTheDocument();
  });

  it("redirects / to /overview", async () => {
    renderApp("/");
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument(),
    );
  });

  it("redirects retired /harnesses to /overview", async () => {
    renderApp("/harnesses");
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument(),
    );
  });

  it("navigates to overview from the HarnessAM brand", async () => {
    renderApp("/settings");
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Settings" })).toBeInTheDocument(),
    );

    fireEvent.click(screen.getByRole("link", { name: /HarnessAM/i }));

    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument(),
    );
  });

  it("keeps the app chrome in English", async () => {
    renderApp("/settings");
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: "Settings" })).toBeInTheDocument(),
    );
    expect(screen.getByRole("link", { name: /^Overview$/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Refresh" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Language/i })).not.toBeInTheDocument();
  });
});

function slashCommandsPayload({ count = 0, reviewCount = 0 }: { count?: number; reviewCount?: number } = {}) {
  return {
    storePath: "/tmp/home/Library/Application Support/harnessam/slash-commands/commands",
    syncStatePath: "/tmp/home/Library/Application Support/harnessam/slash-commands/sync-state.json",
    targets: [
      {
        id: "opencode",
        label: "OpenCode",
        rootPath: "/tmp/home/.config/opencode",
        outputDir: "/tmp/home/.config/opencode/commands",
        invocationPrefix: "/",
        renderFormat: "frontmatter_markdown",
        scope: "global",
        docsUrl: "https://opencode.ai/docs/commands/",
        fileGlob: "*.md",
        supportsFrontmatter: true,
        supportNote: null,
        enabled: true,
        available: true,
        defaultSelected: true,
      },
      {
        id: "claude",
        label: "Claude Code",
        rootPath: "/tmp/home/.claude",
        outputDir: "/tmp/home/.claude/commands",
        invocationPrefix: "/",
        renderFormat: "frontmatter_markdown",
        scope: "global",
        docsUrl: "https://code.claude.com/docs/en/slash-commands",
        fileGlob: "*.md",
        supportsFrontmatter: true,
        supportNote: null,
        enabled: true,
        available: true,
        defaultSelected: true,
      },
      {
        id: "cursor",
        label: "Cursor",
        rootPath: "/tmp/home/.cursor",
        outputDir: "/tmp/home/.cursor/commands",
        invocationPrefix: "/",
        renderFormat: "cursor_plaintext",
        scope: "global",
        docsUrl: "https://cursor.com/changelog/1-6",
        fileGlob: "*.md",
        supportsFrontmatter: false,
        supportNote: null,
        enabled: true,
        available: true,
        defaultSelected: true,
      },
      {
        id: "codex",
        label: "Codex",
        rootPath: "/tmp/home/.codex",
        outputDir: "/tmp/home/.codex/prompts",
        invocationPrefix: "/prompts:",
        renderFormat: "frontmatter_markdown",
        scope: "global",
        docsUrl: "https://developers.openai.com/codex/custom-prompts",
        fileGlob: "*.md",
        supportsFrontmatter: true,
        supportNote: null,
        enabled: true,
        available: true,
        defaultSelected: true,
      },
    ],
    defaultTargets: ["opencode", "claude", "cursor", "codex"],
    commands: Array.from({ length: count }, (_item, index) => ({
      name: `command-${index + 1}`,
      description: `Command ${index + 1}`,
      prompt: "$ARGUMENTS",
      syncTargets: [],
    })),
    reviewCommands: Array.from({ length: reviewCount }, (_item, index) => ({
      reviewRef: `codex:review-${index + 1}`,
      kind: "unmanaged",
      target: "codex",
      targetLabel: "Codex",
      name: `review-${index + 1}`,
      path: `/tmp/home/.codex/prompts/review-${index + 1}.md`,
      description: `Review command ${index + 1}`,
      prompt: "$ARGUMENTS",
      commandExists: false,
      canImport: true,
      actions: ["import"],
      error: null,
    })),
  };
}

function settingsPayload() {
  return {
    storage: {
      platform: "linux",
      configDir: "/tmp/config/harnessam",
      dataDir: "/tmp/data/harnessam",
      stateDir: "/tmp/state/harnessam",
      storeDir: "/tmp/data/harnessam",
      defaultStoreDir: "/tmp/data/harnessam",
      storeConfigPath: "/tmp/config/harnessam/store.json",
      storeSource: "default",
      isCustomStore: false,
      canChangeStore: true,
      changeStoreDisabledReason: null,
      skillsStorePath: "/tmp/data/harnessam/shared",
      marketplaceCachePath: "/tmp/data/harnessam/marketplace",
      settingsPath: "/tmp/config/harnessam/settings.json",
    },
    harnesses: [],
  };
}
