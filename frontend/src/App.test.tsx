import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "./App";
import projectFixtures from "../../tests/fixtures/projects/mock-responses.json";
import { createRouteFetchMock, okJson } from "./test/fetch";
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
    // Focusing a project cell opens its tooltip, which measures itself.
    vi.stubGlobal("ResizeObserver", class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    });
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
        write(userPath + "/document", request);
        userContent = request.body;
        return { ok: true };
      } },
      { match: (url) => url === userPath, response: () => userSkillDetail(userContent) },
    ]);
    renderApp("/skills");
    const project = await screen.findByRole("button", { name: "Open demo in Project A (Claude Code)" });
    // One merged row: the User skill and its project copies share the slug.
    const row = project.closest("tr") as HTMLElement;
    expect(within(row).getByRole("button", { name: "Open demo in Project B (Claude Code) — Locally modified" })).toBeVisible();
    expect(screen.getAllByRole("button", { name: /^Open demo in Project/ }).every((button) => button.closest("tr") === row)).toBe(true);
    expect(screen.queryByRole("combobox", { name: "Workspace" })).not.toBeInTheDocument();
    fireEvent.click(within(row).getByText("demo"));
    const userBody = await screen.findByRole("textbox", { name: "Body (SKILL.md)" });
    expect(userBody).toHaveValue("User source");
    fireEvent.change(userBody, { target: { value: "Edited User" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(write).toHaveBeenNthCalledWith(1, userPath + "/document", expect.objectContaining({ body: "Edited User" })));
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

  it("counts unlabeled User skills separately and selects project skills only in their own scope", async () => {
    const inventory = projectFixtures.pinnedInventory;
    const asset = inventory.items[0];
    stubSkillWorkspace([
      { match: /^\/api\/projects$/, response: { ...projectFixtures.registry, userImportWritesAvailable: true } },
      { match: `/api/projects/${asset.locator.scope.projectId}/inventory/claude/skills`, response: {
        ...inventory, items: [asset, { ...asset, locator: { ...asset.locator, slug: "workspace-only" } }],
      } },
    ]);
    renderApp("/skills");
    const projectRow = await screen.findByRole("checkbox", { name: "Select project asset workspace-only" });
    const unlabeled = screen.getByRole("button", { name: "Unlabeled skills" });
    const projectFilter = screen.getByRole("button", { name: "Project skills" });
    expect(unlabeled).toHaveTextContent("Unlabeled1");
    expect(projectFilter).toHaveTextContent("Project skills1");
    fireEvent.click(screen.getByRole("checkbox", { name: "Select all visible User skills" }));
    expect(projectRow).not.toBeChecked();
    expect(screen.queryByRole("button", { name: /Adopt project assets/ })).not.toBeInTheDocument();

    fireEvent.click(unlabeled);
    expect(screen.getByRole("checkbox", { name: "Deselect demo" })).toBeChecked();
    expect(projectRow).not.toBeInTheDocument();
    fireEvent.click(projectFilter);
    expect(unlabeled).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("checkbox", { name: /^(Select|Deselect) demo$/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox", { name: "Select all visible project skills" }));
    expect(await screen.findByRole("button", { name: "Adopt project assets (1)" })).toBeVisible();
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
    renderApp(`/${route}`);
    fireEvent.click(await screen.findByRole("button", { name: "Open demo in Project A (Claude Code)" }));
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
