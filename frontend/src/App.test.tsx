import { fireEvent, screen, waitFor } from "@testing-library/react";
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

  it("opens and refreshes a project workspace without loading User asset queries", async () => {
    const project = projectFixtures.registry.projects[0];
    const inventoryPath = `/api/projects/${project.id}/inventory/claude/skills`;
    const inventory = projectFixtures.pinnedInventory;
    const issue = { relativePath: ".claude/skills/bad name", reason: "Invalid project asset slug." };
    fetchMock.mockImplementation(createRouteFetchMock([
      { match: (url) => url === "/api/projects", response: projectFixtures.registry },
      { match: inventoryPath, response: { ...inventory, issues: [issue] } },
    ], () => okJson({})));
    renderApp(`/projects/${project.id}/skills`);
    expect(await screen.findByRole("heading", { name: project.name })).toBeVisible();
    expect(await screen.findByRole("button", { name: inventory.items[0].locator.slug })).toBeVisible();
    expect(screen.getByRole("list", { name: "Inventory issues" })).toHaveTextContent(issue.reason);
    expect(screen.queryByRole("link", { name: "Overview" })).not.toBeInTheDocument();
    const requestsBeforeRefresh = fetchMock.mock.calls.filter(([url]) => url === "/api/projects").length;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => {
      expect(fetchMock.mock.calls.filter(([url]) => url === "/api/projects")).toHaveLength(requestsBeforeRefresh + 1);
    });
    expect(fetchMock.mock.calls.every(([url]) => url === "/api/projects" || url === "/api/health" || url === inventoryPath)).toBe(true);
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
