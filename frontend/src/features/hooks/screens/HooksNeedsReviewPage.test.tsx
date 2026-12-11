import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { okJson } from "../../../test/fetch";
import { renderWithAppProviders } from "../../../test/render";
import { getHooksRouteElements } from "../routes";
import HooksPage from "./HooksInUsePage";

const fetchMock = vi.fn();

function columnsFixture() {
  return [
    { harness: "cursor", label: "Cursor", logoKey: "cursor" },
    { harness: "claude", label: "Claude", logoKey: "claude" },
  ];
}

function emptyInventoryFixture() {
  return { columns: columnsFixture(), entries: [] };
}

function unmanagedHooksInventoryFixture() {
  return {
    columns: columnsFixture(),
    entries: [
      {
        id: "hook-1",
        displayName: "Pre-Commit Check",
        kind: "unmanaged",
        canEnable: true,
        spec: {
          id: "hook-1",
          event: "PreCommit",
          command: "npm test",
          description: "Run tests before commit",
        },
        sightings: [{ harness: "cursor", state: "unmanaged" }],
      },
    ],
  };
}

function mixedHooksInventoryFixture() {
  return {
    columns: columnsFixture(),
    entries: [
      {
        id: "managed-hook",
        displayName: "Managed Hook",
        kind: "managed",
        canEnable: true,
        sightings: [{ harness: "cursor", state: "managed" }],
      },
      ...unmanagedHooksInventoryFixture().entries,
    ],
  };
}

function renderPage(route = "/hooks?status=untracked") {
  return renderWithAppProviders(<HooksPage />, { route });
}

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="hooks-location">{location.pathname}{location.search}</output>;
}

function renderRoutes(route: string) {
  return renderWithAppProviders(
    <>
      <Routes>{getHooksRouteElements()}</Routes>
      <LocationProbe />
    </>,
    { route },
  );
}

const projectId = "00000000-0000-4000-8000-00000000000a";
const projectRoot = "/example/project-a";

function mockProjectInventory(inventory: ReturnType<typeof mixedHooksInventoryFixture> | Error = mixedHooksInventoryFixture()) {
  fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
    switch (String(input)) {
      case "/api/hooks":
        if (inventory instanceof Error) throw inventory;
        return okJson(inventory);
      case "/api/projects": return okJson({
        projects: [{ id: projectId, root: projectRoot, name: "Project A", enabledHarnesses: ["claude"], rootStatus: "available" }],
        targets: [],
        observedTargets: [{ harness: "claude", family: "hooks", pathTemplate: ".claude/settings.json", verification: "pending" }],
        transferWritesAvailable: true,
        userImportWritesAvailable: true,
      });
      case `/api/projects/${projectId}/inventory/claude/hooks`: return okJson({
        scope: { kind: "project", projectId }, harness: "claude", family: "hooks", recoveryRequired: false,
        issues: [{ relativePath: ".claude/settings.local.json", reason: "Unable to read hook settings" }],
        items: [
          { id: "managed-hook", name: "Project alias", relativePath: ".claude/settings.json" },
          { id: "project-hook-id", name: "Project-only hook", relativePath: ".claude/settings.json" },
        ],
      });
      default: throw new Error(`Unhandled URL ${String(input)}`);
    }
  });
}

describe("Hooks unified inventory page", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    fetchMock.mockReset();
  });

  it("matches by hook ID and hides project-only rows under the review filter", async () => {
    mockProjectInventory();
    renderPage("/hooks");

    const table = within(await screen.findByRole("table", { name: "Hooks harness matrix" }));
    const copy = await table.findByRole("button", { name: /^Open Project alias in Project A/ });
    expect(within(copy.closest("tr")!).getByRole("checkbox", { name: "Select Managed Hook" })).toBeInTheDocument();
    expect(table.getByRole("button", { name: "Project-only hook" })).toBeInTheDocument();
    expect(table.queryByRole("button", { name: "Project alias" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Filter: All" }));
    fireEvent.click(screen.getByRole("button", { name: /needs review/i }));
    expect(await table.findByRole("checkbox", { name: "Select Pre-Commit Check" })).toBeInTheDocument();
    expect(table.queryByRole("button", { name: "Project-only hook" })).not.toBeInTheDocument();
    expect(table.queryByRole("checkbox", { name: "Select Managed Hook" })).not.toBeInTheDocument();
  });

  it("renders a searchable, read-only project matrix when User inventory is empty", async () => {
    mockProjectInventory(emptyInventoryFixture());
    renderPage("/hooks");

    const onlyHook = await screen.findByRole("button", { name: "Project-only hook" });
    const row = within(onlyHook.closest("tr")!);
    expect(row.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Select all visible hooks" })).toHaveAttribute("aria-disabled", "true");
    expect(within(screen.getByRole("list", { name: "Project notices" })).getByText("Project A: 1 path was skipped.")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "No hooks in use yet" })).not.toBeInTheDocument();
    onlyHook.focus();
    fireEvent.click(onlyHook);
    const detail = within(await screen.findByRole("dialog"));
    expect(detail.getByText(".claude/settings.json", { exact: false })).toBeInTheDocument();
    expect(detail.queryByRole("button", { name: /import|adopt|install|save/i })).not.toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(onlyHook).toHaveFocus();

    const search = screen.getByPlaceholderText("Search by ID, event or command...");
    fireEvent.change(search, { target: { value: "Project-only hook" } });
    expect(screen.getByRole("button", { name: "Project-only hook" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Project alias" })).not.toBeInTheDocument();
  });

  it("shows the User inventory error and keeps available project hooks searchable and read-only", async () => {
    mockProjectInventory(new Error("Unable to read User hooks"));
    renderPage("/hooks");

    expect(await screen.findByRole("alert")).toHaveTextContent("Unable to read User hooks");
    const table = within(await screen.findByRole("table", { name: "Hooks harness matrix" }));
    const alias = await table.findByRole("button", { name: "Project alias" });
    expect(within(alias.closest("tr")!).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(table.getByRole("button", { name: "Sort by Project A" })).toBeInTheDocument();

    fireEvent.change(screen.getByRole("searchbox", { name: /search hooks/i }), { target: { value: "Project-only hook" } });
    expect(table.getByRole("button", { name: "Project-only hook" })).toBeInTheDocument();
    expect(table.queryByRole("button", { name: "Project alias" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Filter: All" }));
    fireEvent.click(screen.getByRole("button", { name: /needs review/i }));
    expect(screen.queryByRole("table", { name: "Hooks harness matrix" })).not.toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Unable to read User hooks");
  });

  it("renders empty state when no hooks need review", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/hooks")) return okJson(emptyInventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() =>
      expect(screen.getByRole("heading", { name: /no hooks need review/i })).toBeInTheDocument(),
    );
  });

  it("renders MatrixTable with discovery columns and Adopt button", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/hooks")) return okJson(unmanagedHooksInventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByRole("table", { name: /Hooks harness matrix|Hooks Matrix/i })).toBeInTheDocument());
    expect(screen.getByText("PreCommit")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Adopt$/i })).toBeInTheDocument();
  });

  it("triggers promote mutation when Adopt button is clicked", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/promote")) {
        expect(init?.method).toBe("POST");
        return okJson({ ok: true });
      }
      if (url.includes("/api/hooks")) return okJson(unmanagedHooksInventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("PreCommit")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: /^Adopt$/i }));
    await waitFor(() =>
      expect(fetchMock.mock.calls.some((call) => String(call[0]).includes("/promote"))).toBe(true),
    );
  });

  it("deep-link status=untracked renders only untracked rows", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/hooks")) return okJson(mixedHooksInventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/hooks?status=untracked");
    await waitFor(() => expect(screen.getByText("PreCommit")).toBeInTheDocument());
    expect(screen.queryByText("Managed Hook")).not.toBeInTheDocument();
  });

  it("renders checkboxes on managed rows", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/hooks")) return okJson(mixedHooksInventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/hooks");
    await waitFor(() => expect(screen.getByText("Managed Hook")).toBeInTheDocument());
    expect(screen.getByRole("checkbox", { name: /select pre-commit check/i })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /select managed hook/i })).toBeInTheDocument();
  });

  it("shows the bulk dock only after an untracked row is selected", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/hooks")) return okJson(mixedHooksInventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage("/hooks");
    await waitFor(() => expect(screen.getByRole("checkbox", { name: /select pre-commit check/i })).toBeInTheDocument());
    expect(screen.queryByRole("toolbar")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox", { name: /select pre-commit check/i }));
    expect(screen.getByRole("toolbar")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /adopt selected/i })).toBeInTheDocument();
  });
});

describe("Hooks legacy route redirects", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", fetchMock);
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/hooks")) return okJson(unmanagedHooksInventoryFixture());
      throw new Error(`Unhandled URL ${url}`);
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    fetchMock.mockReset();
  });

  it("redirects /hooks/use to /hooks without a status filter", async () => {
    renderRoutes("/hooks/use");
    await waitFor(() => expect(screen.getByTestId("hooks-location")).toHaveTextContent("/hooks"));
    expect(screen.getByTestId("hooks-location")).toHaveTextContent(/^\/hooks$/);
  });

  it("redirects /hooks/review to the untracked filter and renders untracked rows", async () => {
    renderRoutes("/hooks/review");
    await waitFor(() => {
      expect(screen.getByTestId("hooks-location")).toHaveTextContent("/hooks?status=untracked");
      expect(screen.getByText("PreCommit")).toBeInTheDocument();
    });
  });

  it("redirects /hooks/unmanaged to the untracked filter and renders untracked rows", async () => {
    renderRoutes("/hooks/unmanaged");
    await waitFor(() => {
      expect(screen.getByTestId("hooks-location")).toHaveTextContent("/hooks?status=untracked");
      expect(screen.getByText("PreCommit")).toBeInTheDocument();
    });
  });
});
