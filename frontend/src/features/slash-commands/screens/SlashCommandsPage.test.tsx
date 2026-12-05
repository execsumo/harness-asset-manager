import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { createRouteFetchMock, errorJson, okJson, staleUserStore, userStoreSnapshot } from "../../../test/fetch";
import { renderWithAppProviders } from "../../../test/render";
import { ProjectContext } from "../../projects/workspace";
import { slashCommandKeys } from "../api/keys";
import SlashCommandsPage from "./SlashCommandsPage";

const fetchMock = vi.fn();

describe("SlashCommandsPage", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", fetchMock);
    window.localStorage.clear();
  });

  afterEach(() => {
    fetchMock.mockReset();
    vi.unstubAllGlobals();
  });

  it("saves a dirty User command after a harness toggle and retains the reviewed store revision", async () => {
    const command = {
      name: "code-review", description: "Review code", prompt: "$ARGUMENTS",
      syncTargets: [{ target: "claude", path: "/user/claude/code-review.md", status: "synced" }],
    };
    let liveCommand = command;
    let revision = "original-command-store";
    const writes = vi.fn();
    const toggle = vi.fn();
    fetchMock.mockImplementation(createRouteFetchMock([
      { match: (url, _input, init) => url === "/api/slash-commands/code-review/sync" && init?.method === "POST",
        response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
          toggle(JSON.parse(String(init?.body)));
          liveCommand = {
            ...liveCommand,
            syncTargets: [...command.syncTargets, {
              target: "codex", path: "/user/codex/code-review.md", status: "synced",
            }],
          };
          return okJson({ ok: true, command: liveCommand, sync: [] });
        } },
      { match: (url, _input, init) => url === "/api/slash-commands/code-review" && init?.method === "PUT",
        response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
          const reviewed = new Headers(init?.headers).get("X-HAM-User-Store-Revision");
          const body = JSON.parse(String(init?.body));
          writes(reviewed, body);
          if (reviewed !== revision) return staleUserStore();
          liveCommand = { ...liveCommand, prompt: body.prompt };
          return okJson({ ok: true, command: liveCommand, sync: [] });
        } },
      { match: (url) => url === "/api/slash-commands?include_archived=true&snapshot=true",
        response: () => userStoreSnapshot(slashCommandsPayload({ commands: [liveCommand] }), revision) },
      { match: (url) => url === "/api/projects", response: { projects: [], targets: [] } },
    ], () => okJson({})));
    const { queryClient } = renderWithAppProviders(
      <ProjectContext.Provider value="project-a"><SlashCommandsPage /></ProjectContext.Provider>,
      { route: "/slash-commands?project=project-a" },
    );
    fireEvent.click(await screen.findByText(command.name));
    const prompt = screen.getByRole("textbox", { name: "Prompt Body" });
    expect(screen.getByText("Destination: User")).toBeVisible();
    fireEvent.change(prompt, { target: { value: "Reviewed prompt edit" } });
    fireEvent.click(screen.getByRole("button", { name: "Enable Codex for code-review" }));
    expect(await screen.findByRole("button", { name: "Disable Codex for code-review" })).toBeVisible();
    expect(toggle).toHaveBeenCalledWith({ targets: ["claude", "codex"] });
    expect(prompt).toHaveValue("Reviewed prompt edit");
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveBeenNthCalledWith(1, "original-command-store", {
      description: "Review code", prompt: "Reviewed prompt edit", preserveTargets: true, metadata: [],
    }));
    await waitFor(() => expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument());

    fireEvent.change(prompt, { target: { value: "Old-store draft" } });
    revision = "replacement-command-store";
    liveCommand = { ...command, prompt: "Replacement prompt", syncTargets: [] };
    await act(async () => { await queryClient.invalidateQueries({ queryKey: slashCommandKeys.all }); });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/The User store changed.*reopen this User detail/)).toBeVisible();
    expect(writes).toHaveBeenNthCalledWith(2, "original-command-store", {
      description: "Review code", prompt: "Old-store draft", preserveTargets: true, metadata: [],
    });
    expect(prompt).toHaveValue("Old-store draft");
    expect(liveCommand.prompt).toBe("Replacement prompt");

    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(prompt).toHaveValue("Replacement prompt");
    fireEvent.change(prompt, { target: { value: "Reviewed replacement prompt" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(writes).toHaveBeenNthCalledWith(3, "replacement-command-store", {
      description: "Review code", prompt: "Reviewed replacement prompt", preserveTargets: true, metadata: [],
    }));
  });

  it("creates a command with selected targets", async () => {
    const requests: Array<{ url: string; body: unknown }> = [];
    fetchMock.mockImplementation(
      createRouteFetchMock([
        {
          match: (url, _input, init) => url === "/api/slash-commands" && init?.method === "POST",
          response: (url: string, _input: RequestInfo | URL, init?: RequestInit) => {
            requests.push({ url, body: JSON.parse(String(init?.body)) });
            return okJson({
              ok: true,
              command: slashCommandsPayload({
                commands: [
                  {
                    name: "code-review",
                    description: "Review code",
                    prompt: "$ARGUMENTS",
                    syncTargets: [],
                  },
                ],
              }).commands[0],
              sync: [],
            });
          },
        },
        { match: "/api/slash-commands", response: slashCommandsPayload() },
      ]),
    );

    renderWithAppProviders(<SlashCommandsPage />);

    await waitFor(() => expect(screen.getByRole("heading", { name: "Slash Commands" })).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "New command" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "code-review" } });
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Review code" } });
    fireEvent.change(screen.getByLabelText("Prompt"), { target: { value: "$ARGUMENTS" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));

    await waitFor(() => expect(requests).toHaveLength(1));
    expect(requests[0].body).toEqual({
      name: "code-review",
      description: "Review code",
      prompt: "$ARGUMENTS",
      targets: ["claude", "codex"],
    });

    const dialog = await screen.findByRole("dialog", { name: "Slash command details code-review" });
    expect(within(dialog).getByRole("heading", { name: "code-review", level: 2 })).toBeInTheDocument();
    expect(within(getDetailHeader(dialog, "slash-command-detail-shell__chrome")).queryByText("Managed command")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("heading", { name: "About" })).not.toBeInTheDocument();
    expect(within(dialog).getByRole("region", { name: "Document" })).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Description")).toHaveValue("Review code");
    expect(within(dialog).getByLabelText("Prompt Body")).toHaveValue("$ARGUMENTS");
    expect(within(dialog).queryByRole("button", { name: "Preview" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "New slash command" })).not.toBeInTheDocument();
  });

  it("opens an edit detail sheet with normalized sections", async () => {
    fetchMock.mockImplementation(
      createRouteFetchMock([
        {
          match: "/api/slash-commands",
          response: slashCommandsPayload({
            commands: [
              {
                name: "code-review",
                description: "Review code",
                prompt: "$ARGUMENTS",
                syncTargets: [
                  {
                    target: "claude",
                    path: "/tmp/home/.claude/commands/code-review.md",
                    status: "synced",
                  },
                  {
                    target: "codex",
                    path: "/tmp/home/.codex/prompts/not-written.md",
                    status: "not_selected",
                  },
                ],
              },
            ],
          }),
        },
      ]),
    );

    renderWithAppProviders(<SlashCommandsPage />);

    fireEvent.click(await screen.findByText("code-review"));

    const dialog = screen.getByRole("dialog", { name: "Slash command details code-review" });
    expect(within(dialog).getByRole("heading", { name: "code-review", level: 2 })).toBeInTheDocument();
    expect(within(dialog).queryByText("/code-review")).not.toBeInTheDocument();
    expect(within(dialog).queryByText("/prompts:code-review")).not.toBeInTheDocument();
    expect(within(dialog).getByLabelText("Name (Immutable)")).toHaveValue("code-review");
    expect(within(getDetailHeader(dialog, "slash-command-detail-shell__chrome")).queryByText("Managed command")).not.toBeInTheDocument();
    expect(within(dialog).queryByRole("heading", { name: "About" })).not.toBeInTheDocument();
    expect(within(dialog).getByRole("region", { name: "Document" })).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Description")).toHaveValue("Review code");
    expect(within(dialog).getByLabelText("Prompt Body")).toHaveValue("$ARGUMENTS");
    expect(within(dialog).queryByRole("button", { name: "Preview" })).not.toBeInTheDocument();

    const documentSection = within(dialog).getByRole("region", { name: "Document" });
    const harnessesHeading = within(dialog).getByRole("heading", { name: "Harnesses" });
    expect(Boolean(documentSection.compareDocumentPosition(harnessesHeading) & Node.DOCUMENT_POSITION_FOLLOWING)).toBe(true);
    expect(within(dialog).queryByRole("heading", { name: "Locations" })).not.toBeInTheDocument();

    expect(within(dialog).queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
  });

  it("keeps the edit form open after editing a command", async () => {
    const requests: Array<{ url: string; body: unknown }> = [];
    let commands = [
      {
        name: "code-review",
        description: "Review code",
        prompt: "$ARGUMENTS",
        syncTargets: [
          {
            target: "claude",
            path: "/tmp/home/.claude/commands/code-review.md",
            status: "synced",
          },
        ],
      },
    ];

    fetchMock.mockImplementation(
      createRouteFetchMock([
        {
          match: (url, _input, init) => url === "/api/slash-commands/code-review" && init?.method === "PUT",
          response: (url: string, _input: RequestInfo | URL, init?: RequestInit) => {
            const parsedBody = JSON.parse(String(init?.body));
            requests.push({ url, body: parsedBody });
            const updated = {
              name: "code-review",
              description: parsedBody.description,
              prompt: parsedBody.prompt,
              syncTargets: [
                {
                  target: "claude",
                  path: "/tmp/home/.claude/commands/code-review.md",
                  status: "synced",
                },
              ],
            };
            commands = [updated];
            return okJson({
              ok: true,
              command: updated,
              sync: [],
            });
          },
        },
        {
          match: "/api/slash-commands",
          response: () => slashCommandsPayload({ commands }),
        },
      ]),
    );

    renderWithAppProviders(<SlashCommandsPage />);

    fireEvent.click(await screen.findByText("code-review"));
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Review code carefully" } });
    fireEvent.change(screen.getByLabelText("Prompt Body"), { target: { value: "Review this diff carefully." } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(requests).toHaveLength(1));
    expect(requests[0].body).toEqual({
      description: "Review code carefully",
      prompt: "Review this diff carefully.",
      preserveTargets: true,
      metadata: [],
    });
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === "PUT");
    expect(new Headers(put?.[1]?.headers).get("X-HAM-User-Store-Revision")).toBeNull();

    expect(screen.getByLabelText("Description")).toHaveValue("Review code carefully");
    expect(screen.getByLabelText("Prompt Body")).toHaveValue("Review this diff carefully.");
  });

  it("keeps the edit form open when saving fails", async () => {
    fetchMock.mockImplementation(
      createRouteFetchMock([
        {
          match: (url, _input, init) => url === "/api/slash-commands/code-review" && init?.method === "PUT",
          response: errorJson("Unable to save slash command."),
        },
        {
          match: "/api/slash-commands",
          response: slashCommandsPayload({
            commands: [
              {
                name: "code-review",
                description: "Review code",
                prompt: "$ARGUMENTS",
                syncTargets: [],
              },
            ],
          }),
        },
      ]),
    );

    renderWithAppProviders(<SlashCommandsPage />);

    fireEvent.click(await screen.findByText("code-review"));
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Review code carefully" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(screen.getByText("Unable to save slash command.")).toBeInTheDocument());
    expect(screen.getByLabelText("Description")).toHaveValue("Review code carefully");
  });

  it("confirms the canonical save and names only outputs with sync warnings", async () => {
    const path = "/api/slash-commands/code-review";
    let command = {
      name: "code-review", description: "Review code", prompt: "Old prompt", syncTargets: [],
    };
    const sync = [
      { target: "claude", path: "/user/claude/code-review.md", status: "blocked_modified_file" },
      { target: "codex", path: "/user/codex/code-review.md", status: "failed" },
      { target: "cursor", path: "/user/cursor/code-review.md", status: "synced" },
    ];
    fetchMock.mockImplementation(createRouteFetchMock([
      {
        match: (url, _input, init) => url === path && init?.method === "PUT",
        response: (_url: string, _input: RequestInfo | URL, init?: RequestInit) => {
          const body = JSON.parse(String(init?.body));
          expect(body.preserveTargets).toBe(true);
          command = { ...command, prompt: body.prompt };
          return okJson({ ok: false, command, sync });
        },
      },
      { match: "/api/slash-commands", response: () => slashCommandsPayload({ commands: [command] }) },
    ]));

    renderWithAppProviders(<SlashCommandsPage />);
    fireEvent.click(await screen.findByText(command.name));
    fireEvent.change(screen.getByLabelText("Prompt Body"), { target: { value: "New draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    const warning = await screen.findByText(/Saved code-review to Harness Asset Manager/);
    expect(warning).toHaveTextContent("Claude Code was left unchanged.");
    expect(warning).toHaveTextContent("Codex failed to sync.");
    expect(warning).not.toHaveTextContent(/cursor/i);
    expect(screen.queryByText("Successfully updated code-review")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Prompt Body")).toHaveValue("New draft");
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
  });

  it("keeps all sync targets unchecked when an existing command is disabled everywhere", async () => {
    fetchMock.mockImplementation(
      createRouteFetchMock([
        {
          match: "/api/slash-commands",
          response: slashCommandsPayload({
            commands: [
              {
                name: "print-1-9",
                description: "打印1-9",
                prompt: "用最简单的python打印最快的1-9",
                syncTargets: [
                  {
                    target: "claude",
                    path: "/tmp/home/.claude/commands/print-1-9.md",
                    status: "not_selected",
                  },
                  {
                    target: "codex",
                    path: "/tmp/home/.codex/prompts/print-1-9.md",
                    status: "not_selected",
                  },
                ],
              },
            ],
          }),
        },
      ]),
    );

    renderWithAppProviders(<SlashCommandsPage />);

    fireEvent.click(await screen.findByText("print-1-9"));

    const dialog = screen.getByRole("dialog", { name: "Slash command details print-1-9" });
    expect(within(dialog).getByRole("button", { name: "Enable Claude Code for print-1-9" })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Enable Codex for print-1-9" })).toBeInTheDocument();
  });

  it("toggles harnesses from the adopted command detail sheet", async () => {
    const requests: Array<{ url: string; body: unknown }> = [];
    fetchMock.mockImplementation(
      createRouteFetchMock([
        {
          match: (url, _input, init) => url === "/api/slash-commands/code-review/sync" && init?.method === "POST",
          response: (url: string, _input: RequestInfo | URL, init?: RequestInit) => {
            requests.push({ url, body: JSON.parse(String(init?.body)) });
            return okJson({
              ok: true,
              command: null,
              sync: [],
            });
          },
        },
        {
          match: "/api/slash-commands",
          response: slashCommandsPayload({
            commands: [
              {
                name: "code-review",
                description: "Review code",
                prompt: "$ARGUMENTS",
                syncTargets: [
                  {
                    target: "claude",
                    path: "/tmp/home/.claude/commands/code-review.md",
                    status: "synced",
                  },
                  {
                    target: "codex",
                    path: "/tmp/home/.codex/prompts/code-review.md",
                    status: "synced",
                  },
                ],
              },
            ],
          }),
        },
      ]),
    );

    renderWithAppProviders(<SlashCommandsPage />);

    fireEvent.click(await screen.findByText("code-review"));
    const dialog = screen.getByRole("dialog", { name: "Slash command details code-review" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Disable Codex for code-review" }));

    await waitFor(() => expect(requests).toHaveLength(1));
    expect(requests[0].body).toEqual({ targets: ["claude"] });
  });

  it("opens delete confirmation from detail with raw command name", async () => {
    fetchMock.mockImplementation(
      createRouteFetchMock([
        {
          match: "/api/slash-commands",
          response: slashCommandsPayload({
            commands: [
              {
                name: "code-review",
                description: "Review code",
                prompt: "$ARGUMENTS",
                syncTargets: [],
              },
            ],
          }),
        },
      ]),
    );

    renderWithAppProviders(<SlashCommandsPage />);

    fireEvent.click(await screen.findByText("code-review"));
    const dialog = screen.getByRole("dialog", { name: "Slash command details code-review" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

    expect(screen.getByRole("heading", { name: "Delete code-review?" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Delete /code-review?" })).not.toBeInTheDocument();
  });

  it("renders slash commands in the matrix", async () => {
    fetchMock.mockImplementation(
      createRouteFetchMock([
        {
          match: "/api/slash-commands",
          response: slashCommandsPayload({
            commands: [
              {
                name: "code-review",
                description: "Review code",
                prompt: "$ARGUMENTS",
                syncTargets: [
                  {
                    target: "claude",
                    path: "/tmp/home/.claude/commands/code-review.md",
                    status: "synced",
                  },
                ],
              },
            ],
          }),
        },
      ]),
    );

    renderWithAppProviders(<SlashCommandsPage />);

    expect(await screen.findByRole("table", { name: "Slash commands target matrix" })).toBeInTheDocument();
    expect(screen.getByText("code-review")).toBeInTheDocument();
    expect(screen.queryByText("/prompts:code-review")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Disable Claude Code for code-review")).toBeInTheDocument();
    expect(screen.getByLabelText("Enable Codex for code-review")).toBeInTheDocument();
    expect(screen.getByLabelText("Active on 1 of 2 targets")).toBeInTheDocument();
  });

  it("bulk-enables a selected command on one target", async () => {
    const requests: Array<{ url: string; body: unknown }> = [];
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/slash-commands/code-review/sync" && init?.method === "POST") {
        requests.push({ url, body: JSON.parse(String(init.body)) });
        return okJson({ ok: true, command: null, sync: [] });
      }
      if (url === "/api/slash-commands?include_archived=true") return okJson(slashCommandsPayload({
        commands: [{
          name: "code-review",
          description: "Review code",
          prompt: "$ARGUMENTS",
          syncTargets: [{ target: "claude", path: "/tmp/code-review.md", status: "synced" }],
        }],
      }));
      throw new Error(`Unhandled URL ${url}`);
    });

    renderWithAppProviders(<SlashCommandsPage />);

    await screen.findByRole("table", { name: "Slash commands target matrix" });
    fireEvent.click(screen.getByRole("checkbox", { name: "Select code-review" }));
    const toolbar = screen.getByRole("toolbar", { name: "Bulk actions" });
    fireEvent.click(within(toolbar).getByRole("button", { name: "Harnesses" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Codex" }));
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));

    await waitFor(() => expect(requests).toHaveLength(1));
    expect(requests[0].body).toEqual({ targets: ["claude", "codex"] });
  });

  it("renders star buttons for starred and unstarred slash commands in the matrix and toggles star", async () => {
    const requests: Array<{ url: string; body: unknown }> = [];
    fetchMock.mockImplementation(
      createRouteFetchMock([
        {
          match: (url, _input, init) => url === "/api/slash-commands/summarize/tags" && init?.method === "PUT",
          response: (url: string, _input: RequestInfo | URL, init?: RequestInit) => {
            requests.push({ url, body: JSON.parse(String(init?.body)) });
            return okJson({ tags: ["starred", "review"] });
          },
        },
        {
          match: "/api/slash-commands",
          response: slashCommandsPayload({
            commands: [
              {
                name: "summarize",
                description: "Summarize text",
                prompt: "$ARGUMENTS",
                syncTargets: [],
                tags: ["review"],
              },
              {
                name: "explain",
                description: "Explain code",
                prompt: "$ARGUMENTS",
                syncTargets: [],
                tags: ["starred"],
              },
            ],
          }),
        },
      ]),
    );

    renderWithAppProviders(<SlashCommandsPage />);

    expect(await screen.findByRole("table", { name: "Slash commands target matrix" })).toBeInTheDocument();

    const unstarBtn = screen.getByRole("button", { name: "Unstar explain" });
    expect(unstarBtn).toBeInTheDocument();
    expect(unstarBtn.className).toContain("skill-star-btn--active");

    const starBtn = screen.getByRole("button", { name: "Star summarize" });
    expect(starBtn).toBeInTheDocument();
    expect(starBtn.className).not.toContain("skill-star-btn--active");

    fireEvent.click(starBtn);

    await waitFor(() => expect(requests).toHaveLength(1));
    expect(requests[0].body).toEqual({ tags: ["starred", "review"] });
  });
});

function slashCommandsPayload({
  commands = [],
}: {
  commands?: Array<{
    name: string;
    description: string;
    prompt: string;
    syncTargets: unknown[];
    tags?: string[];
  }>;
} = {}) {
  return {
    storePath: "/tmp/home/Library/Application Support/harnessam/slash-commands/commands",
    syncStatePath: "/tmp/home/Library/Application Support/harnessam/slash-commands/sync-state.json",
    targets: [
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
    defaultTargets: ["claude", "codex"],
    commands,
    reviewCommands: [],
  };
}

function getDetailHeader(container: HTMLElement, className: string): HTMLElement {
  const header = container.querySelector(`.${className}`);
  expect(header).not.toBeNull();
  return header as HTMLElement;
}
