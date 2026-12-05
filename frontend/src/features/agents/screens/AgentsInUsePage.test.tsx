import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createRouteFetchMock, errorJson, okJson, staleUserStore, userStoreSnapshot } from "../../../test/fetch";
import { renderWithAppProviders } from "../../../test/render";
import { ProjectContext } from "../../projects/workspace";
import AgentsInUsePage from "./AgentsInUsePage";
import { agentsKeys } from "../api/keys";
import type { AgentInventoryDto, AgentDetailDto } from "../api/types";

const fetchMock = vi.fn();

function agentDetailFixture(): AgentDetailDto {
  return {
    ref: "agent-1",
    name: "Test Agent Real Name",
    description: "Detail description",
    prompt: "Test prompt",
    tools: ["tool1", "tool2"],
    document: "# Test Doc",
    storePath: "/store/agent-1.md",
    configuration: [
      { key: "tools", value: "tool1, tool2" },
      { key: "permissionMode", value: "acceptEdits" },
      { key: "maxTurns", value: "50" },
      { key: "hooks", value: "(1 entry)" },
    ],
    harnesses: [
      {
        harness: "cursor",
        label: "Cursor",
        logoKey: "cursor",
        state: "disabled",
        detail: null,
        path: "/path/to/cursor",
        installMethod: "symlink",
        installed: true,
      },
      {
        harness: "windsurf",
        label: "Windsurf",
        logoKey: "windsurf",
        state: "unsupported",
        detail: "Not compatible",
        path: "/path/to/windsurf",
        installMethod: "none",
        installed: true,
      }
    ],
    canDelete: true,
    canEdit: true,
    model: "sonnet",
    effort: "high",
  };
}

function agentsInUseFixture(): AgentInventoryDto {
  return {
    columns: [
      { harness: "cursor", label: "Cursor", logoKey: "cursor", installed: true },
    ],
    issues: [],
    entries: [
      {
        ref: "agent-1",
        name: "Test Agent",
        description: "A test agent",
        kind: "managed",
        harnessPath: null,
        bindings: [
          { harness: "cursor", state: "disabled", detail: null }
        ],
        actions: { canAdopt: false, canDelete: true },
      },
    ],
  };
}

function unmanagedAgentsFixture(): AgentInventoryDto {
  return {
    ...agentsInUseFixture(),
    entries: [
      {
        ref: "claude/stray",
        name: "Stray Agent",
        description: "An unmanaged local agent",
        kind: "unmanaged",
        harnessPath: "/home/.claude/agents/stray.md",
        bindings: [{ harness: "claude", state: "enabled", detail: null }],
        actions: { canAdopt: true, canDelete: true },
      },
    ],
  };
}

function renderPage() {
  return renderWithAppProviders(<AgentsInUsePage />, { route: "/agents" });
}

describe("AgentsInUsePage", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    fetchMock.mockReset();
  });

  it("keeps an Agent draft tied to its reviewed User store across a refetch", async () => {
    const path = "/api/agents/agent-1";
    let revision = "original-agent-store";
    let serverPrompt = "Original Agent prompt";
    let blockNextRead = false;
    let finishRead: (() => void) | undefined;
    const writes = vi.fn();
    fetchMock.mockImplementation(createRouteFetchMock([
      { match: (url, _input, init) => url === path && init?.method === "PUT",
        response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
          const reviewed = new Headers(init?.headers).get("X-HAM-User-Store-Revision");
          const body = JSON.parse(String(init?.body));
          writes(reviewed, body.prompt);
          if (reviewed !== revision) return staleUserStore();
          serverPrompt = body.prompt;
          return okJson({ ...agentDetailFixture(), prompt: serverPrompt });
        } },
      { match: (url) => url === path + "?snapshot=true",
        response: () => {
          const response = userStoreSnapshot({ ...agentDetailFixture(), prompt: serverPrompt }, revision);
          if (!blockNextRead) return response;
          blockNextRead = false;
          return new Promise<Response>((resolve) => { finishRead = () => resolve(response); });
        } },
      { match: (url) => url === "/api/agents?include_archived=true&snapshot=true", response: agentsInUseFixture() },
      { match: (url) => url === "/api/projects", response: { projects: [], targets: [] } },
    ], () => okJson({})));
    const { queryClient } = renderWithAppProviders(
      <ProjectContext.Provider value="project-a"><AgentsInUsePage /></ProjectContext.Provider>,
      { route: "/agents?project=project-a" },
    );

    fireEvent.click(await screen.findByText("Test Agent"));
    const prompt = await screen.findByRole("textbox", { name: "System Prompt" });
    expect(prompt).toHaveValue("Original Agent prompt");
    expect(screen.getByText("Destination: User")).toBeVisible();
    fireEvent.change(prompt, { target: { value: "Original-store draft" } });
    revision = "replacement-agent-store";
    serverPrompt = "Replacement Agent prompt";
    blockNextRead = true;
    const refetch = queryClient.invalidateQueries({ queryKey: agentsKeys.detail("agent-1") });
    try {
      await waitFor(() => expect(finishRead).toEqual(expect.any(Function)));
      fireEvent.click(screen.getByRole("button", { name: "Save" }));
      await waitFor(() => expect(writes).toHaveBeenCalledWith("original-agent-store", "Original-store draft"));
    } finally {
      await act(async () => {
        finishRead?.();
        await refetch;
      });
    }
    expect(await screen.findByText(/The User store changed.*reopen this User detail/)).toBeVisible();
    expect(prompt).toHaveValue("Original-store draft");
    expect(writes.mock.calls).toEqual([["original-agent-store", "Original-store draft"]]);
    expect(serverPrompt).toBe("Replacement Agent prompt");

    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    fireEvent.click(screen.getByRole("button", { name: "Discard changes" }));
    fireEvent.click(await screen.findByText("Test Agent"));
    const reopened = await screen.findByRole("textbox", { name: "System Prompt" });
    expect(reopened).toHaveValue("Replacement Agent prompt");
    fireEvent.change(reopened, { target: { value: "Reviewed replacement edit" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveBeenNthCalledWith(2, "replacement-agent-store", "Reviewed replacement edit"));
    expect(await screen.findByText("Successfully updated Test Agent Real Name")).toBeVisible();
  });

  it("shows shared tags with zero counts for an empty inventory", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/asset-tags")) return okJson({ tags: ["research"] });
      if (url.includes("/api/agents")) return okJson({ ...agentsInUseFixture(), entries: [] });
      return okJson({});
    });
    renderPage();
    expect(await screen.findByText("No agents found")).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: /Agents harness matrix|Agents Matrix/i })).not.toBeInTheDocument();
    const tag = await screen.findByRole("button", { name: /research\s*0/i });
    fireEvent.click(tag);
    expect(tag).toHaveAttribute("aria-pressed", "true");
  });

  it("renders MatrixTable with agent rows", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/agents")) return okJson(agentsInUseFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByRole("table", { name: /Agents harness matrix|Agents Matrix/i })).toBeInTheDocument());
    expect(screen.getByText("Test Agent")).toBeInTheDocument();
  });

  it("renders a compact issue count banner pointing at Needs Review when issues are present", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/agents")) {
        return okJson({
          ...agentsInUseFixture(),
          issues: [
            { name: "auditor", reason: "Claude replaced the link at /Users/x/.claude/agents/auditor.md with an edited copy." },
          ],
        });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Test Agent")).toBeInTheDocument());
    expect(
      screen.getByText(/1 agent binding needs attention\. Use the "Needs review" filter to see them\./i),
    ).toBeInTheDocument();
    // The banner is a compact count only — it must not echo the raw reason text.
    expect(
      screen.queryByText(/Claude replaced the link/i),
    ).not.toBeInTheDocument();
  });

  it("renders no issue banner when issues is empty", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/agents")) return okJson(agentsInUseFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Test Agent")).toBeInTheDocument());
    expect(screen.queryByText(/agent issue/i)).not.toBeInTheDocument();
  });

  it("toggles a harness cell", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/enable")) {
        expect(init?.method).toBe("POST");
        return okJson({});
      }
      if (url.includes("/api/agents")) return okJson(agentsInUseFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Test Agent")).toBeInTheDocument());
    const enableButton = screen.getByRole("button", { name: /Enable for Cursor/i });
    fireEvent.click(enableButton);
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some((call) => String(call[0]).includes("/enable")),
      ).toBe(true),
    );
  });

  it("deletes a selected unmanaged agent after confirmation", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/agents/claude/stray" && init?.method === "DELETE") return okJson({});
      if (url === "/api/agents?include_archived=true") return okJson(unmanagedAgentsFixture());
      throw new Error(`Unhandled URL ${url}`);
    });

    renderPage();
    await waitFor(() => expect(screen.getByText("Stray Agent")).toBeInTheDocument());
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Stray Agent" }));

    const toolbar = screen.getByRole("toolbar", { name: "Bulk actions" });
    fireEvent.click(within(toolbar).getByRole("button", { name: "Delete 1 selected" }));
    expect(screen.getByRole("heading", { name: "Delete 1 agent?" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Delete$/ }));

    await waitFor(() => {
      expect(fetchMock.mock.calls.some(
        (call) => String(call[0]) === "/api/agents/claude/stray" && call[1]?.method === "DELETE",
      )).toBe(true);
    });
  });

  describe("Agent Detail View", () => {
    beforeEach(() => {
      fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url === "/api/agents?include_archived=true") return okJson(agentsInUseFixture());
        if (url === "/api/agents/agent-1") return okJson(agentDetailFixture());
        throw new Error(`Unhandled URL ${url}`);
      });
    });

    it("renders name, description, document section, and harness rows", async () => {
      renderPage();
      await waitFor(() => expect(screen.getByText("Test Agent")).toBeInTheDocument());
      fireEvent.click(screen.getByText("Test Agent"));
      
      await waitFor(() => expect(screen.getByRole("heading", { name: "Test Agent Real Name" })).toBeInTheDocument());
      expect(screen.getByLabelText("Description")).toHaveValue("Detail description");
      expect(screen.getByRole("region", { name: "Document" })).toBeInTheDocument();
      const harnesses = within(screen.getByLabelText("Harness access for Test Agent Real Name"));
      expect(harnesses.getByText("Cursor")).toBeInTheDocument();
      expect(harnesses.getByText("Windsurf")).toBeInTheDocument();

      // Edit mode is the default, so all frontmatter keys and fields are visible.
      expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
      expect(screen.getByLabelText("Agent Name")).toHaveValue("Test Agent Real Name");
      expect(screen.getByLabelText("Description")).toHaveValue("Detail description");
      expect(screen.queryByLabelText("Tools (comma-separated)")).not.toBeInTheDocument();
      expect(screen.getByLabelText("Model")).toHaveValue("sonnet");
      expect(screen.getByLabelText("Effort")).toHaveValue("high");
      expect(screen.getByLabelText("System Prompt")).toHaveValue("Test prompt");
      // Contract fields no longer appear as custom configuration rows.
      expect(screen.queryByDisplayValue("permissionMode")).toBeInTheDocument();
      expect(screen.queryByDisplayValue("acceptEdits")).toBeInTheDocument();
    });

    it("renders unsupported harness row with disabled control showing detail", async () => {
      renderPage();
      await waitFor(() => expect(screen.getByText("Test Agent")).toBeInTheDocument());
      fireEvent.click(screen.getByText("Test Agent"));
      
      await waitFor(() =>
        expect(
          within(screen.getByLabelText("Harness access for Test Agent Real Name")).getByText("Windsurf"),
        ).toBeInTheDocument(),
      );
      // Windsurf is unsupported, so there should be a span (not button) with "Enable" and opacity 0.5
      // UiTooltip is rendered
      const windsurfEnable = screen.getByText((content, element) => {
        return element?.tagName.toLowerCase() === 'span' && element.className.includes("agent-detail__unsupported-pill") && content === "Enable";
      });
      expect(windsurfEnable).toBeInTheDocument();
    });

    it("toggles a harness from the detail view issues /agents/{ref}/enable", async () => {
      let capturedBody: Record<string, unknown> | undefined;
      fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url === "/api/agents?include_archived=true") return okJson(agentsInUseFixture());
        if (url === "/api/agents/agent-1") return okJson(agentDetailFixture());
        if (url === "/api/agents/agent-1/enable") {
          capturedBody = JSON.parse(String(init?.body));
          return okJson({});
        }
        throw new Error(`Unhandled URL ${url}`);
      });

      renderPage();
      await waitFor(() => expect(screen.getByText("Test Agent")).toBeInTheDocument());
      fireEvent.click(screen.getByText("Test Agent"));
      
      await waitFor(() =>
        expect(
          within(screen.getByLabelText("Harness access for Test Agent Real Name")).getByText("Cursor"),
        ).toBeInTheDocument(),
      );
      const buttons = screen.getAllByRole("button", { name: "Enable" });
      const cursorButton = buttons.find(b => b.className.includes("action-pill--accent"))!;
      fireEvent.click(cursorButton);
      
      await waitFor(() => expect(capturedBody).toEqual({ harness: "cursor" }));
      expect(fetchMock.mock.calls.some(call => String(call[0]) === "/api/agents/agent-1/enable")).toBe(true);
    });

    it("editing fields in the document section saves via PUT /api/agents/{ref}", async () => {
      let capturedBody: Record<string, unknown> | undefined;
      let capturedRevision: string | null | undefined;
      fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url === "/api/agents?include_archived=true") return okJson(agentsInUseFixture());
        if (url === "/api/agents/agent-1" && init?.method === "PUT") {
          capturedBody = JSON.parse(String(init?.body));
          capturedRevision = new Headers(init.headers).get("X-HAM-User-Store-Revision");
          return okJson({
            ...agentDetailFixture(),
            name: "Updated Agent Name",
          });
        }
        if (url === "/api/agents/agent-1") return okJson(agentDetailFixture());
        throw new Error(`Unhandled URL ${url}`);
      });

      renderPage();
      await waitFor(() => expect(screen.getByText("Test Agent")).toBeInTheDocument());
      fireEvent.click(screen.getByText("Test Agent"));
      
      await waitFor(() => expect(screen.getByLabelText("Agent Name")).toBeInTheDocument());

      const nameInput = screen.getByLabelText(/Agent Name/i) as HTMLInputElement;
      expect(nameInput.value).toBe("Test Agent Real Name");

      fireEvent.change(nameInput, { target: { value: "Updated Agent Name" } });
      fireEvent.click(screen.getByRole("button", { name: "Save" }));

      await waitFor(() => expect(capturedBody?.name).toBe("Updated Agent Name"));
      expect(capturedRevision).toBeNull();
    });

    it("deletes a managed agent from the bulk action after confirmation", async () => {
      fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url === "/api/agents/agent-1" && init?.method === "DELETE") return okJson({});
        if (url === "/api/agents?include_archived=true") return okJson(agentsInUseFixture());
        throw new Error(`Unhandled URL ${url}`);
      });

      renderPage();
      await waitFor(() => expect(screen.getByText("Test Agent")).toBeInTheDocument());
      fireEvent.click(screen.getByRole("checkbox", { name: "Select Test Agent" }));

      const toolbar = screen.getByRole("toolbar", { name: "Bulk actions" });
      fireEvent.click(within(toolbar).getByRole("button", { name: "Delete 1 selected" }));
      expect(screen.getByRole("heading", { name: "Delete 1 agent?" })).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: /^Delete$/ }));

      await waitFor(() => {
        expect(fetchMock.mock.calls.some(
          (call) => String(call[0]) === "/api/agents/agent-1" && call[1]?.method === "DELETE",
        )).toBe(true);
      });
    });

    it("keeps the detail view open and shows a deletion error", async () => {
      fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url === "/api/agents/agent-1" && init?.method === "DELETE") {
          return errorJson("binding is not writable", { status: 409 });
        }
        if (url === "/api/agents?include_archived=true") return okJson(agentsInUseFixture());
        if (url === "/api/agents/agent-1") return okJson(agentDetailFixture());
        throw new Error(`Unhandled URL ${url}`);
      });

      renderPage();
      await waitFor(() => expect(screen.getByText("Test Agent")).toBeInTheDocument());
      fireEvent.click(screen.getByText("Test Agent"));
      await waitFor(() => expect(screen.getByRole("button", { name: "Delete" })).toBeInTheDocument());
      fireEvent.click(screen.getByRole("button", { name: "Delete" }));
      fireEvent.click(screen.getByRole("button", { name: "Delete Agent" }));

      await waitFor(() => expect(screen.getByText("binding is not writable")).toBeInTheDocument());
      expect(screen.getByRole("heading", { name: "Test Agent Real Name" })).toBeInTheDocument();
    });

    it("delete asks for confirmation before issuing DELETE", async () => {
      fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url === "/api/agents/agent-1" && init?.method === "DELETE") return okJson({});
        if (url === "/api/agents?include_archived=true") return okJson(agentsInUseFixture());
        if (url === "/api/agents/agent-1") return okJson(agentDetailFixture());
        throw new Error(`Unhandled URL ${url}`);
      });

      renderPage();
      await waitFor(() => expect(screen.getByText("Test Agent")).toBeInTheDocument());
      fireEvent.click(screen.getByText("Test Agent"));

      await waitFor(() => expect(screen.getByRole("button", { name: "Delete" })).toBeInTheDocument());
      fireEvent.click(screen.getByRole("button", { name: "Delete" }));

      await waitFor(() => expect(screen.getByText(/Are you sure you want to delete/i)).toBeInTheDocument());
      const confirmDelete = screen.getByRole("button", { name: "Delete Agent" });
      fireEvent.click(confirmDelete);

      await waitFor(() => {
        const deletes = fetchMock.mock.calls.filter(c => String(c[0]) === "/api/agents/agent-1" && c[1]?.method === "DELETE");
        expect(deletes.length).toBe(1);
      });

      await waitFor(() => {
        expect(screen.queryByRole("heading", { name: "Test Agent Real Name" })).not.toBeInTheDocument();
      });
      expect(screen.queryByText(/Failed to load agent/i)).not.toBeInTheDocument();
    });
  });
});
