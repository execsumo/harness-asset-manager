import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { okJson } from "../../../test/fetch";
import { renderWithAppProviders } from "../../../test/render";
import type { McpInventoryDto } from "../api/management-types";
import McpInUsePage from "./McpInUsePage";

const fetchMock = vi.fn();
let storage: Map<string, string>;

function inventoryFixture(): McpInventoryDto {
  return {
    columns: [
      { harness: "codex", label: "Codex", logoKey: "codex", installed: true, configPresent: true, mcpWritable: true },
      { harness: "claude", label: "Claude", logoKey: "claude", installed: true, configPresent: true, mcpWritable: true },
      { harness: "cursor", label: "Cursor", logoKey: "cursor", installed: true, configPresent: true, mcpWritable: true },
    ],
    entries: [
      {
        archived: false,
        name: "exa",
        displayName: "Exa Search",
        kind: "managed",
        canEnable: true,
        enabledStatus: "enabled",
        availabilityStatus: "available",
        availabilityReason: null,
        mcpStatus: { kind: "available", reason: null },
        installConfigStatus: { hasFields: false, missingRequired: [], configured: true },
        spec: {
          name: "exa",
          displayName: "Exa Search",
          source: { kind: "marketplace", locator: "exa" },
          transport: "http",
          url: "https://exa.run.tools",
          installedAt: "2026-04-21T00:00:00Z",
          revision: "abc",
        },
        sightings: [
          { harness: "codex", state: "managed" },
          { harness: "claude", state: "missing" },
          { harness: "cursor", state: "missing" },
        ],
      },
      {
        archived: false,
        name: "ctx",
        displayName: "Context7",
        kind: "managed",
        canEnable: true,
        enabledStatus: "disabled",
        availabilityStatus: "unavailable",
        availabilityReason: null,
        mcpStatus: {
          kind: "unchecked",
          reason: null,
        },
        installConfigStatus: { hasFields: false, missingRequired: [], configured: true },
        spec: {
          name: "ctx",
          displayName: "Context7",
          source: { kind: "marketplace", locator: "context7" },
          transport: "stdio",
          command: "uvx",
          args: ["context7-mcp"],
          installedAt: "2026-04-21T00:00:00Z",
          revision: "def",
        },
        sightings: [
          { harness: "codex", state: "missing" },
          { harness: "claude", state: "missing" },
          { harness: "cursor", state: "missing" },
        ],
      },
    ],
  };
}

function driftInventoryFixture(): McpInventoryDto {
  const inventory = inventoryFixture();
  return {
    ...inventory,
    entries: [
      {
        ...inventory.entries[0],
        mcpStatus: {
          kind: "connection_issue",
          reason: null,
        },
        sightings: [
          { harness: "codex", state: "managed" },
          { harness: "claude", state: "drifted", driftDetail: "changed=url" },
          { harness: "cursor", state: "missing" },
        ],
      },
      inventory.entries[1],
    ],
  };
}

function emptyInventory() {
  return { columns: [], entries: [] };
}

function marketplaceDetailFixture(overrides: Record<string, unknown> = {}) {
  return {
    qualifiedName: "exa",
    managedName: "exa",
    displayName: "Exa Search",
    description: "Fast search.",
    iconUrl: null,
    isRemote: true,
    connections: [],
    tools: [],
    resources: [],
    prompts: [],
    capabilityCounts: { tools: 0, resources: 0, prompts: 0 },
    externalUrl: "https://registry.modelcontextprotocol.io/?q=exa",
    installConfig: { required: false, fields: [] },
    ...overrides,
  };
}

function unmanagedInventoryFixture(): McpInventoryDto {
  return {
    columns: [
      { harness: "codex", label: "Codex", logoKey: "codex", installed: true, configPresent: true, mcpWritable: true },
      { harness: "claude", label: "Claude", logoKey: "claude", installed: true, configPresent: true, mcpWritable: true },
    ],
    entries: [
      {
        archived: false,
        name: "context7",
        displayName: "Context7",
        kind: "unmanaged",
        canEnable: false,
        enabledStatus: "disabled",
        availabilityStatus: "unavailable",
        availabilityReason: null,
        mcpStatus: { kind: "unchecked", reason: null },
        installConfigStatus: { hasFields: false, missingRequired: [], configured: true },
        spec: null,
        sightings: [
          { harness: "codex", state: "unmanaged" },
          { harness: "claude", state: "unmanaged" },
        ],
      },
    ],
  };
}

function identicalByServerFixture() {
  return {
    harnesses: [],
    issues: [],
    servers: [
      {
        name: "context7",
        identical: true,
        canonicalSpec: {
          name: "context7",
          displayName: "context7",
          source: { kind: "adopted", locator: "cursor:context7" },
          transport: "stdio",
          command: "uvx",
          args: ["context7-mcp"],
          installedAt: "2026-04-21T00:00:00Z",
          revision: "abc",
        },
        marketplaceLink: null,
        sightings: [
          {
            harness: "codex",
            label: "Codex",
            logoKey: "codex",
            configPath: "/c/.codex/mcp.json",
            payloadPreview: { command: "uvx", args: ["context7-mcp"] },
            spec: {
              name: "context7",
              displayName: "context7",
              source: { kind: "adopted", locator: "codex:context7" },
              transport: "stdio",
              command: "uvx",
              args: ["context7-mcp"],
              installedAt: "2026-04-21T00:00:00Z",
              revision: "abc",
            },
            env: [],
          },
          {
            harness: "claude",
            label: "Claude",
            logoKey: "claude",
            configPath: "/c/.claude.json",
            payloadPreview: { command: "uvx", args: ["context7-mcp"] },
            spec: {
              name: "context7",
              displayName: "context7",
              source: { kind: "adopted", locator: "claude:context7" },
              transport: "stdio",
              command: "uvx",
              args: ["context7-mcp"],
              installedAt: "2026-04-21T00:00:00Z",
              revision: "abc",
            },
            env: [],
          },
        ],
      },
    ],
  };
}

function differingByServerFixture() {
  return {
    harnesses: [],
    issues: [],
    servers: [
      {
        name: "context7",
        identical: false,
        canonicalSpec: null,
        marketplaceLink: null,
        sightings: [
          {
            harness: "codex",
            label: "Codex",
            logoKey: "codex",
            configPath: "/c/.codex/mcp.json",
            payloadPreview: { command: "uvx", args: ["context7-mcp"] },
            spec: {
              name: "context7",
              displayName: "context7",
              source: { kind: "adopted", locator: "codex:context7" },
              transport: "stdio",
              command: "uvx",
              args: ["context7-mcp"],
              installedAt: "2026-04-21T00:00:00Z",
              revision: "abc",
            },
            env: [],
          },
          {
            harness: "claude",
            label: "Claude",
            logoKey: "claude",
            configPath: "/c/.claude.json",
            payloadPreview: { url: "https://context7.example" },
            spec: {
              name: "context7",
              displayName: "context7",
              source: { kind: "adopted", locator: "claude:context7" },
              transport: "http",
              url: "https://context7.example",
              installedAt: "2026-04-21T00:00:00Z",
              revision: "def",
            },
            env: [],
          },
        ],
      },
    ],
  };
}

function renderPage(route = "/mcp") {
  return renderWithAppProviders(<McpInUsePage />, { route });
}

const projectId = "00000000-0000-4000-8000-00000000000a";
const projectRoot = "/example/project-a";

function mockProjectInventory(inventory: McpInventoryDto | Error = inventoryFixture()) {
  fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
    switch (String(input)) {
      case "/api/mcp/servers?include_archived=true":
        if (inventory instanceof Error) throw inventory;
        return okJson(inventory);
      case "/api/projects": return okJson({
        projects: [{ id: projectId, root: projectRoot, name: "Project A", enabledHarnesses: ["claude"], rootStatus: "available" }],
        targets: [],
        observedTargets: [{ harness: "claude", family: "mcp", pathTemplate: ".mcp.json", verification: "pending" }],
        transferWritesAvailable: true,
        userImportWritesAvailable: true,
      });
      case `/api/projects/${projectId}/inventory/claude/mcp`: return okJson({
        scope: { kind: "project", projectId }, harness: "claude", family: "mcp", recoveryRequired: false, issues: [],
        items: [
          { id: "exa", name: "Project Alias", relativePath: ".mcp.json" },
          { id: "EXA", name: "Project Docs", relativePath: ".mcp.json" },
        ],
      });
      default: throw new Error(`Unhandled URL ${String(input)}`);
    }
  });
}

describe("McpInUsePage", () => {
  beforeEach(() => {
    storage = new Map();
    Object.defineProperty(window, "localStorage", {
      configurable: true,
      value: {
        getItem: vi.fn((key: string) => storage.get(key) ?? null),
        setItem: vi.fn((key: string, value: string) => {
          storage.set(key, value);
        }),
        removeItem: vi.fn((key: string) => {
          storage.delete(key);
        }),
      },
    });
    vi.stubGlobal("fetch", fetchMock);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    fetchMock.mockReset();
  });

  it("matches project copies by exact server name and keeps selection User-only", async () => {
    mockProjectInventory();
    renderPage();

    const table = within(await screen.findByRole("table", { name: "MCP server harness matrix" }));
    const matchedCopy = await table.findByRole("button", { name: /^Open Project Alias in Project A/ });
    const matchedRow = within(matchedCopy.closest("tr")!);
    expect(matchedRow.getByRole("button", { name: "Open detail for Exa Search" })).toBeInTheDocument();
    const projectRow = within(table.getByRole("button", { name: "Project Docs" }).closest("tr")!);
    expect(projectRow.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(projectRow.queryByRole("button", { name: /adopt|install|import/i })).not.toBeInTheDocument();
    expect(table.queryByRole("button", { name: /create.*Project A/i })).not.toBeInTheDocument();

    const sort = table.getByRole("button", { name: "Sort by Project A" });
    fireEvent.click(sort);
    expect(table.getAllByRole("row")[1]).toBe(matchedCopy.closest("tr"));
    fireEvent.click(sort);
    expect(within(table.getAllByRole("row")[1]).getByRole("button", { name: "Open detail for Context7" })).toBeInTheDocument();

    fireEvent.click(table.getByRole("checkbox", { name: "Select all visible MCP servers" }));
    expect(matchedRow.getByRole("checkbox")).toBeChecked();
    expect(projectRow.queryByRole("checkbox")).not.toBeInTheDocument();

    const search = screen.getByPlaceholderText("Search by name or transport...");
    fireEvent.change(search, { target: { value: "Project Docs" } });
    expect(screen.getByRole("button", { name: "Project Docs" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open detail for Exa Search" })).not.toBeInTheDocument();
    fireEvent.change(search, { target: { value: "Project Alias" } });
    expect(screen.queryByRole("table", { name: "MCP server harness matrix" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Project Alias" })).not.toBeInTheDocument();
  });

  it("shows the matching project server in All when its User entry is archived", async () => {
    const inventory = inventoryFixture();
    inventory.entries[0].archived = true;
    mockProjectInventory(inventory);
    renderPage();

    const projectAlias = await screen.findByRole("button", { name: "Project Alias" });
    expect(within(projectAlias.closest("tr")!).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Open detail for Exa Search" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Filter: All" }));
    fireEvent.click(screen.getByRole("button", { name: /archived/i }));
    const archived = await screen.findByRole("button", { name: "Open detail for Exa Search" });
    expect(within(archived.closest("tr")!).getByRole("button", { name: /^Open Project Alias in Project A/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Project Alias" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Project Docs" })).not.toBeInTheDocument();
  });

  it("shows the User inventory error and keeps available project servers searchable and read-only", async () => {
    mockProjectInventory(new Error("Unable to read User MCP servers"));
    renderPage();

    expect(await screen.findByRole("alert")).toHaveTextContent("Unable to read User MCP servers");
    const table = within(await screen.findByRole("table", { name: "MCP server harness matrix" }));
    const alias = await table.findByRole("button", { name: "Project Alias" });
    expect(within(alias.closest("tr")!).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(table.getByRole("button", { name: "Sort by Project A" })).toBeInTheDocument();

    fireEvent.change(screen.getByRole("searchbox", { name: /search mcp servers/i }), { target: { value: "Project Docs" } });
    expect(table.getByRole("button", { name: "Project Docs" })).toBeInTheDocument();
    expect(table.queryByRole("button", { name: "Project Alias" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Filter: All" }));
    fireEvent.click(screen.getByRole("button", { name: /archived/i }));
    expect(screen.queryByRole("table", { name: "MCP server harness matrix" })).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Unable to read User MCP servers");
  });

  it("renders an empty state with a marketplace CTA when no servers are in use", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers")) return okJson(emptyInventory());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: /no mcp servers in use yet/i })).toBeInTheDocument(),
    );
    expect(screen.getByRole("link", { name: /open marketplace/i })).toHaveAttribute(
      "href",
      "/marketplace/mcp",
    );
  });

  it("renders the matrix for each server in use", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers")) return okJson(inventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    expect(screen.getByRole("table", { name: "MCP server harness matrix" })).toBeInTheDocument();
    expect(screen.getByText("Context7")).toBeInTheDocument();
    expect(screen.getByLabelText("Enabled on 1 of 3 writable harnesses")).toBeInTheDocument();
    expect(screen.getByLabelText("Enabled on 0 of 3 writable harnesses")).toBeInTheDocument();
  });

  it("renders the matrix view", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers")) return okJson(inventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() =>
      expect(screen.getByRole("table", { name: "MCP server harness matrix" })).toBeInTheDocument(),
    );
    expect(screen.getByLabelText("Enabled on 1 of 3 writable harnesses")).toBeInTheDocument();
  });

  it("filters servers by search input", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers")) return okJson(inventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/mcp/use?view=matrix");
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    const searchBox = screen.getByLabelText(/search mcp servers/i);
    fireEvent.change(searchBox, { target: { value: "exa" } });
    await waitFor(() => expect(screen.queryByText("Context7")).not.toBeInTheDocument());
    expect(screen.getByText("Exa Search")).toBeInTheDocument();
  });

  it("opens detail from matrix row identity", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa")) {
        return okJson({
          ...inventoryFixture().entries[0],
          env: [],
          configChoices: [],
          marketplaceLink: null,
        });
      }
      if (url.includes("/api/mcp/servers")) return okJson(inventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/mcp/use?view=matrix");
    await waitFor(() => expect(screen.getByRole("button", { name: "Open detail for Exa Search" })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Open detail for Exa Search" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) => String(call[0]).includes("/api/mcp/servers/exa")),
      ).toBe(true),
    );
  });

  it("surfaces the bulk action bar when a card is checked", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers")) return okJson(inventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    const checkbox = screen.getByRole("checkbox", { name: /select exa search/i });
    fireEvent.click(checkbox);
    await waitFor(() =>
      expect(screen.getByRole("toolbar", { name: /bulk actions/i })).toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: /uninstall 1 selected/i })).toBeInTheDocument();
  });

  it("keeps harness bulk actions disabled until the selected mutation settles", async () => {
    let resolveEnable!: (response: Response) => void;
    const pendingEnable = new Promise<Response>((resolve) => {
      resolveEnable = resolve;
    });
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa/enable")) return pendingEnable;
      if (url.includes("/api/mcp/servers")) return okJson(inventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("checkbox", { name: /select exa search/i }));
    fireEvent.click(screen.getByRole("button", { name: "Harnesses" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Claude" }));
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => expect(screen.getByRole("button", { name: "Applying" })).toBeDisabled());
    resolveEnable(okJson({ ok: true }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Harnesses" })).not.toBeInTheDocument());
  });

  it("uses the shared confirm dialog for bulk uninstall", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers")) return okJson(inventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("checkbox", { name: /select exa search/i }));
    fireEvent.click(screen.getByRole("button", { name: /uninstall 1 selected/i }));

    await waitFor(() =>
      expect(screen.getByRole("heading", { name: /uninstall 1 server\?/i })).toBeInTheDocument(),
    );
    expect(screen.queryByText(/confirm uninstall/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/drifted harness entries are preserved/i)).not.toBeInTheDocument();
    expect(screen.getByText(/delete its bindings from all harnesses where it is currently present/i)).toBeInTheDocument();
  });

  it("calls enable when a harness cell is toggled", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa/enable")) {
        expect(init?.method).toBe("POST");
        return okJson({ ok: true });
      }
      if (url.includes("/api/mcp/servers/exa/availability/check")) {
        expect(init?.method).toBe("POST");
        return okJson({
          ok: true,
          name: "exa",
          availabilityStatus: "available",
          availabilityReason: null,
        });
      }
      if (url.includes("/api/marketplace/mcp/items/exa")) {
        return okJson(marketplaceDetailFixture());
      }
      if (url.includes("/api/mcp/servers")) return okJson(inventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Enable Exa Search on Claude" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) =>
          String(call[0]).includes("/api/mcp/servers/exa/enable"),
        ),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) =>
          String(call[0]).includes("/api/mcp/servers/exa/availability/check"),
        ),
      ).toBe(true),
    );
  });

  it("checks availability automatically for managed servers with no cached result", async () => {
    const inventory = inventoryFixture();
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa/availability/check")) {
        expect(init?.method).toBe("POST");
        return okJson({
          ok: true,
          name: "exa",
          availabilityStatus: "available",
          availabilityReason: null,
        });
      }
      if (url.includes("/api/mcp/servers")) {
        return okJson({
          ...inventory,
          entries: [
            {
              ...inventory.entries[0],
              availabilityStatus: "unavailable",
              availabilityReason: null,
              mcpStatus: {
                kind: "unchecked",
                reason: null,
              },
            },
            inventory.entries[1],
          ],
        });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) =>
          String(call[0]).includes("/api/mcp/servers/exa/availability/check"),
        ),
      ).toBe(true),
    );
  });

  it("does not check availability automatically when a connection failure is cached", async () => {
    const inventory = inventoryFixture();
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa/availability/check")) {
        return okJson({
          ok: true,
          name: "exa",
          availabilityStatus: "available",
          availabilityReason: null,
        });
      }
      if (url.includes("/api/mcp/servers")) {
        expect(init?.method ?? "GET").toBe("GET");
        return okJson({
          ...inventory,
          entries: [
            {
              ...inventory.entries[0],
              availabilityStatus: "unavailable",
              availabilityReason: "Connection refused",
              mcpStatus: {
                kind: "connection_issue",
                reason: "Connection refused",
              },
            },
            inventory.entries[1],
          ],
        });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());

    expect(
      fetchMock.mock.calls.some((call) =>
        String(call[0]).includes("/api/mcp/servers/exa/availability/check"),
      ),
    ).toBe(false);
  });

  it("refreshes availability after enabling from the detail binding row", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa/enable")) {
        expect(init?.method).toBe("POST");
        return okJson({ ok: true });
      }
      if (url.includes("/api/mcp/servers/exa/availability/check")) {
        expect(init?.method).toBe("POST");
        return okJson({
          ok: true,
          name: "exa",
          availabilityStatus: "available",
          availabilityReason: null,
        });
      }
      if (url.includes("/api/marketplace/mcp/items/exa")) {
        return okJson({
          qualifiedName: "exa",
          managedName: "exa",
          displayName: "Exa Search",
          description: "Fast search.",
          iconUrl: null,
          isRemote: false,
          connections: [],
          tools: [],
          resources: [],
          prompts: [],
          capabilityCounts: { tools: 0, resources: 0, prompts: 0 },
          externalUrl: "https://registry.modelcontextprotocol.io/?q=exa",
          installConfig: { required: false, fields: [] },
        });
      }
      if (url.includes("/api/mcp/servers/exa")) {
        return okJson({
          ...inventoryFixture().entries[0],
          env: [],
          configChoices: [],
          marketplaceLink: null,
        });
      }
      if (url.includes("/api/mcp/servers")) return okJson(inventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/mcp/use?server=exa");
    await waitFor(() => expect(screen.getByRole("heading", { name: "Exa Search" })).toBeInTheDocument());
    fireEvent.click(screen.getAllByRole("button", { name: "Enable" })[0]);

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) =>
          String(call[0]).includes("/api/mcp/servers/exa/enable"),
        ),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) =>
          String(call[0]).includes("/api/mcp/servers/exa/availability/check"),
        ),
      ).toBe(true),
    );
  });

  it("uses enable when no install config is required", async () => {
    const inventory = inventoryFixture();
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa/enable")) {
        expect(init?.method).toBe("POST");
        return okJson({ ok: true });
      }
      if (url.includes("/api/marketplace/mcp/items/exa")) {
        return okJson(marketplaceDetailFixture());
      }
      if (url.includes("/api/mcp/servers")) return okJson(inventory);
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Enable Exa Search on Claude" }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) =>
          String(call[0]).includes("/api/mcp/servers/exa/enable"),
        ),
      ).toBe(true),
    );
  });

  it("does not fetch registry config when install fields are optional only", async () => {
    const inventory = inventoryFixture();
    inventory.entries[0] = {
      ...inventory.entries[0],
      installConfigStatus: {
        hasFields: true,
        missingRequired: [],
        configured: true,
      },
    };
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa/enable")) {
        expect(init?.method).toBe("POST");
        return okJson({ ok: true });
      }
      if (url.includes("/api/marketplace/mcp/items/exa")) {
        throw new Error("registry detail should not be loaded for optional-only fields");
      }
      if (url.includes("/api/mcp/servers")) return okJson(inventory);
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Enable Exa Search on Claude" }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) =>
          String(call[0]).includes("/api/mcp/servers/exa/enable"),
        ),
      ).toBe(true),
    );
    expect(
      fetchMock.mock.calls.some((call) =>
        String(call[0]).includes("/api/marketplace/mcp/items/exa"),
      ),
    ).toBe(false);
  });

  it("collects required install config before enabling a harness", async () => {
    const inventory = inventoryFixture();
    inventory.entries[0] = {
      ...inventory.entries[0],
      installConfigStatus: {
        hasFields: true,
        missingRequired: ["EXA_API_KEY"],
        configured: false,
      },
      mcpStatus: {
        kind: "needs_config",
        reason: null,
      },
    };
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa/enable")) {
        expect(init?.method).toBe("POST");
        expect(JSON.parse(String(init?.body))).toEqual({
          harness: "claude",
          config: { EXA_API_KEY: "secret" },
        });
        return okJson({ ok: true });
      }
      if (url.includes("/api/marketplace/mcp/items/exa")) {
        return okJson(marketplaceDetailFixture({
          installConfig: {
            required: true,
            fields: [
              {
                name: "EXA_API_KEY",
                label: "EXA_API_KEY",
                description: "Exa API key",
                format: "string",
                required: true,
                secret: true,
                default: null,
              },
            ],
          },
        }));
      }
      if (url.includes("/api/mcp/servers")) return okJson(inventory);
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Enable Exa Search on Claude" }));

    await waitFor(() =>
      expect(screen.getAllByRole("heading", { name: /configure exa search/i }).length).toBeGreaterThan(0),
    );
    fireEvent.change(screen.getByLabelText(/EXA_API_KEY/), {
      target: { value: "secret" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) =>
          String(call[0]).includes("/api/mcp/servers/exa/enable"),
        ),
      ).toBe(true),
    );
  });

  it("blocks multi-select enable when one selected server needs config", async () => {
    const inventory = inventoryFixture();
    inventory.entries[0] = {
      ...inventory.entries[0],
      installConfigStatus: {
        hasFields: true,
        missingRequired: ["EXA_API_KEY"],
        configured: false,
      },
      mcpStatus: {
        kind: "needs_config",
        reason: null,
      },
    };
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa/set-harnesses")) {
        throw new Error("multi-select should not enable servers that need config");
      }
      if (url.includes("/api/mcp/servers")) return okJson(inventory);
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("checkbox", { name: /select exa search/i }));
    fireEvent.click(screen.getByRole("checkbox", { name: /select context7/i }));
    fireEvent.click(screen.getByRole("button", { name: /^enable all$/i }));

    await waitFor(() =>
      expect(screen.getByText(/exa search requires credentials/i)).toBeInTheDocument(),
    );
    expect(
      fetchMock.mock.calls.some((call) =>
        String(call[0]).includes("/api/mcp/servers/exa/set-harnesses"),
      ),
    ).toBe(false);
  });

  it("opens detail instead of toggling all when a server has a different config", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers/exa")) {
        return okJson({
          ...driftInventoryFixture().entries[0],
          env: [],
          configChoices: [],
          marketplaceLink: null,
        });
      }
      if (url.includes("/api/mcp/servers")) return okJson(driftInventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Exa Search")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Resolve config for Exa Search on Claude" }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) => String(call[0]).includes("/api/mcp/servers/exa")),
      ).toBe(true),
    );
  });

  it("renders the empty state when status=untracked and no unmanaged configs exist", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers")) return okJson(inventoryFixture());
      if (url.includes("/api/mcp/unmanaged/by-server")) return okJson({ harnesses: [], servers: [], issues: [] });
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/mcp?status=untracked");
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: /no local MCP configs need review|no mcp configs need review/i })).toBeInTheDocument(),
    );
  });

  it("renders identity-first rows and directly adopts identical unmanaged servers under status=untracked", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/unmanaged/adopt")) {
        expect(init?.method).toBe("POST");
        const body = init?.body ? JSON.parse(init.body as string) : {};
        expect(body.name).toBe("context7");
        return okJson({
          ok: true,
          server: { name: "context7", displayName: "context7" },
          succeeded: ["codex", "claude"],
          failed: [],
        });
      }
      if (url.includes("/api/mcp/servers")) return okJson(unmanagedInventoryFixture());
      if (url.includes("/api/mcp/unmanaged/by-server"))
        return okJson(identicalByServerFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/mcp?status=untracked");
    await waitFor(() => expect(screen.getByText("Context7")).toBeInTheDocument());
    expect(screen.getByText(/Identical/)).toBeInTheDocument();
    const adoptButton = screen.getByRole("button", { name: /^Adopt$/ });
    expect(adoptButton).toBeInTheDocument();

    fireEvent.click(adoptButton);
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) => String(call[0]).includes("/api/mcp/unmanaged/adopt")),
      ).toBe(true),
    );
  });

  it("renders choose-config action and adopts via dialog when unmanaged server differs", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/unmanaged/adopt")) {
        expect(init?.method).toBe("POST");
        const body = init?.body ? JSON.parse(init.body as string) : {};
        expect(body.name).toBe("context7");
        expect(body.observedHarness).toBe("codex");
        return okJson({
          ok: true,
          server: { name: "context7", displayName: "context7" },
          succeeded: ["codex", "claude"],
          failed: [],
        });
      }
      if (url.includes("/api/mcp/servers")) return okJson(unmanagedInventoryFixture());
      if (url.includes("/api/mcp/unmanaged/by-server"))
        return okJson(differingByServerFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/mcp?status=untracked");
    await waitFor(() => expect(screen.getByText("Context7")).toBeInTheDocument());
    expect(screen.getByText(/Differs across harnesses/)).toBeInTheDocument();
    const chooseButton = screen.getByRole("button", { name: /^Choose config$/ });
    fireEvent.click(chooseButton);

    await waitFor(() => expect(screen.getByRole("dialog")).toBeInTheDocument());
    const confirmButton = screen.getByRole("button", { name: /^Adopt$/i });
    fireEvent.click(confirmButton);

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) => String(call[0]).includes("/api/mcp/unmanaged/adopt")),
      ).toBe(true),
    );
  });

  it("renders Adopt identical servers (N) header action under status=untracked and executes adoption", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/unmanaged/adopt")) {
        expect(init?.method).toBe("POST");
        return okJson({
          ok: true,
          server: { name: "context7", displayName: "context7" },
          succeeded: ["codex", "claude"],
          failed: [],
        });
      }
      if (url.includes("/api/mcp/servers")) return okJson(unmanagedInventoryFixture());
      if (url.includes("/api/mcp/unmanaged/by-server"))
        return okJson(identicalByServerFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/mcp?status=untracked");
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Adopt identical servers \(1\)/i })).toBeInTheDocument(),
    );
    fireEvent.click(screen.getByRole("button", { name: /Adopt identical servers \(1\)/i }));

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) => String(call[0]).includes("/api/mcp/unmanaged/adopt")),
      ).toBe(true),
    );
  });

  it("bulk selects and adopts selected unmanaged servers", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/unmanaged/adopt")) {
        expect(init?.method).toBe("POST");
        return okJson({
          ok: true,
          server: { name: "context7", displayName: "context7" },
          succeeded: ["codex", "claude"],
          failed: [],
        });
      }
      if (url.includes("/api/mcp/servers")) return okJson(unmanagedInventoryFixture());
      if (url.includes("/api/mcp/unmanaged/by-server"))
        return okJson(identicalByServerFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/mcp?status=untracked");
    await waitFor(() => expect(screen.getByText("Context7")).toBeInTheDocument());

    const checkbox = screen.getByRole("checkbox", { name: /select context7/i });
    fireEvent.click(checkbox);

    await waitFor(() =>
      expect(screen.getByRole("toolbar", { name: /bulk actions/i })).toBeInTheDocument(),
    );
    const adoptSelectedButton = screen.getByRole("button", { name: /adopt selected/i });
    fireEvent.click(adoptSelectedButton);

    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) => String(call[0]).includes("/api/mcp/unmanaged/adopt")),
      ).toBe(true),
    );
  });

  it("opens needs-review detail sheet when clicking unmanaged server", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/servers")) return okJson(unmanagedInventoryFixture());
      if (url.includes("/api/mcp/unmanaged/by-server"))
        return okJson(identicalByServerFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/mcp?status=untracked");
    await waitFor(() => expect(screen.getByRole("button", { name: "Open detail for Context7" })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Open detail for Context7" }));

    await waitFor(() =>
      expect(screen.getByRole("dialog", { name: /MCP config to review context7/i })).toBeInTheDocument(),
    );
  });

  it("pressure-test: mixed managed and unmanaged servers render under 'All', filter under untracked, and fire mutations", async () => {
    const mixedInventory: McpInventoryDto = {
      columns: [
        { harness: "codex", label: "Codex", logoKey: "codex", installed: true, configPresent: true, mcpWritable: true },
        { harness: "claude", label: "Claude", logoKey: "claude", installed: true, configPresent: true, mcpWritable: true },
      ],
      entries: [
        {
          archived: false,
          name: "exa",
          displayName: "Exa Search",
          kind: "managed",
          canEnable: true,
          enabledStatus: "enabled",
          availabilityStatus: "available",
          availabilityReason: null,
          mcpStatus: { kind: "available", reason: null },
          installConfigStatus: { hasFields: false, missingRequired: [], configured: true },
          spec: {
            name: "exa",
            displayName: "Exa Search",
            source: { kind: "marketplace", locator: "exa" },
            transport: "http",
            url: "https://exa.run.tools",
            installedAt: "2026-04-21T00:00:00Z",
            revision: "abc",
          },
          sightings: [
            { harness: "codex", state: "managed" },
            { harness: "claude", state: "missing" },
          ],
        },
        {
          archived: false,
          name: "context7",
          displayName: "Context7",
          kind: "unmanaged",
          canEnable: false,
          enabledStatus: "disabled",
          availabilityStatus: "unavailable",
          availabilityReason: null,
          mcpStatus: { kind: "unchecked", reason: null },
          installConfigStatus: { hasFields: false, missingRequired: [], configured: true },
          spec: null,
          sightings: [
            { harness: "codex", state: "unmanaged" },
            { harness: "claude", state: "unmanaged" },
          ],
        },
      ],
    };

    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/mcp/unmanaged/adopt")) {
        expect(init?.method).toBe("POST");
        return okJson({
          ok: true,
          server: { name: "context7", displayName: "Context7" },
          succeeded: ["codex", "claude"],
          failed: [],
        });
      }
      if (url.includes("/api/mcp/servers/exa/enable")) {
        return okJson({ ok: true, succeeded: ["claude"], failed: [] });
      }
      if (url.includes("/api/mcp/servers")) return okJson(mixedInventory);
      if (url.includes("/api/mcp/unmanaged/by-server")) return okJson(identicalByServerFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    // (a) both kinds visible under "All"
    const { unmount } = renderPage("/mcp");
    await waitFor(() => {
      expect(screen.getByText("Exa Search")).toBeInTheDocument();
      expect(screen.getByText("Context7")).toBeInTheDocument();
    });

    // Verify managed row has coverage
    expect(screen.getByLabelText("Enabled on 1 of 2 writable harnesses")).toBeInTheDocument();
    // Verify unmanaged row has adopt button inline under All
    const adoptButton = screen.getByRole("button", { name: /^Adopt$/ });
    expect(adoptButton).toBeInTheDocument();
    unmount();

    // (b) untracked filter isolates unmanaged
    renderPage("/mcp?status=untracked");
    await waitFor(() => {
      expect(screen.getByText("Context7")).toBeInTheDocument();
      expect(screen.queryByText("Exa Search")).not.toBeInTheDocument();
    });

    // (c) adopt flows fire the right controller calls
    const adoptBtn = screen.getByRole("button", { name: /^Adopt$/ });
    fireEvent.click(adoptBtn);
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) => String(call[0]).includes("/api/mcp/unmanaged/adopt")),
      ).toBe(true),
    );
  });
});
