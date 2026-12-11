import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { errorJson, okJson } from "../../test/fetch";
import { renderWithAppProviders } from "../../test/render";
import { useUnmanageHookMutation } from "../hooks/api/management-queries";
import { projectFamilyFromSegment, projectKeys, type ProjectObservedInventory, type ProjectRegistry } from "./model";
import {
  arrangeMatrixRows, ProjectColumnCells, ProjectColumnHeaders, ProjectOnlyMatrixRow,
  useProjectColumns, type ProjectColumnFamily, type ProjectSortKey,
} from "./public";

const projects: ProjectRegistry["projects"] = ["Beta", "Alpha"].map((name) => ({
  id: name.toLowerCase(), name, root: `/example/${name.toLowerCase()}`, rootStatus: "available",
  enabledHarnesses: ["codex"], locationRevision: 0,
}));

const sharedId = "project-hook:z-opaque";
const alphaItems = [{ id: sharedId, name: "Alpha Hook", relativePath: ".codex/hooks.json" }];
const betaItems = [
  { id: "project-hook:a-opaque", name: "Zebra Hook", relativePath: ".codex/hooks.json" },
  { id: sharedId, name: "Alpha Hook", relativePath: ".codex/config.toml", description: "Observed at Beta" },
];

function Matrix({ family, search = "", includeUser = false }: {
  family: ProjectColumnFamily; search?: string; includeUser?: boolean;
}) {
  const model = useProjectColumns(family);
  const [sort, setSort] = useState<{ key: "name" | ProjectSortKey; direction: "asc" | "desc" }>({ key: "name", direction: "asc" });
  const users = includeUser ? [{ id: sharedId, name: "User Hook" }, { id: "user-only", name: "User Only" }] : [];
  const projectOnly = model.projectOnly(new Set(users.map(({ id }) => id)), search, false);
  const rows = arrangeMatrixRows(users, ({ name }) => name, ({ id }) => id, projectOnly, sort, model);
  return <>
    {model.notices}
    <table aria-label="Project matrix">
      <thead><tr><th colSpan={3}>Asset</th>
        <ProjectColumnHeaders model={model} sortKey={sort.key} direction={sort.direction}
          onSort={(key) => setSort({ key, direction: "desc" })} />
        <th colSpan={2}>Coverage</th></tr></thead>
      <tbody>{rows.map(({ kind, entry, name, slug }) => kind === "project"
        ? <ProjectOnlyMatrixRow key={slug} entry={entry} model={model} harnessCount={0}
            selection={{ selectable: new Set([slug]), checked: new Set(), toggle: vi.fn() }} />
        : <tr key={slug}><td colSpan={3}>{name}</td>
            <ProjectColumnCells model={model} slug={slug} name={name} installable /><td colSpan={2} /></tr>)}</tbody>
    </table>
    {model.overlay}
  </>;
}

function load(family: ProjectObservedInventory["family"], override?: Partial<ProjectObservedInventory>, {
  missingAlpha = false, failAlpha = false, allowUnmanage = false,
} = {}) {
  let unmanaged = false;
  const registry = {
    projects, targets: [], transferWritesAvailable: true, userImportWritesAvailable: true,
    observedTargets: (family === "hooks" ? [".codex/hooks.json", ".codex/config.toml"] : [".codex/config.toml"])
      .map((pathTemplate) => ({ family, harness: "codex", pathTemplate, verification: "pending" })),
  } satisfies ProjectRegistry;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    if (path === "/api/projects") return okJson({ ...registry, projects: projects.map((project) => (
      missingAlpha && project.id === "alpha" ? { ...project, rootStatus: "missing" } : project
    )) });
    if (allowUnmanage && path === `/api/hooks/${encodeURIComponent(sharedId)}/unmanage` && init?.method === "POST") {
      unmanaged = true;
      return okJson({ ok: true });
    }
    const match = /^\/api\/projects\/(alpha|beta)\/inventory\/codex\/(hooks|mcp)$/.exec(path);
    if (!match || (init?.method ?? "GET") !== "GET") throw new Error(`Unexpected request ${path}`);
    const id = match[1];
    if (failAlpha && id === "alpha") return errorJson("Could not read project inventory");
    const items = id === "alpha" ? alphaItems : betaItems;
    return okJson({ scope: { kind: "project", projectId: id }, harness: "codex", family,
      items: unmanaged ? items.map((item) => item.id === sharedId
        ? { ...item, id: "project-hook:fallback", name: "Stop · 1" } : item) : items,
      recoveryRequired: false, issues: [], ...override });
  });
  vi.spyOn(globalThis, "fetch").mockImplementation(fetchMock);
  return fetchMock;
}

const matrixRows = () => within(screen.getByRole("table")).getAllByRole("row").slice(1);

afterEach(() => vi.restoreAllMocks());

describe("read-only project matrix", () => {
  it("refreshes scoped project inventories when a User hook loses its managed identity", async () => {
    load("hooks", undefined, { allowUnmanage: true });
    function UnmanageHook() {
      const mutation = useUnmanageHookMutation();
      return <button type="button" onClick={() => mutation.mutate(sharedId)}>Unmanage User hook</button>;
    }
    const { queryClient } = renderWithAppProviders(<><UnmanageHook /><Matrix family="hooks" includeUser /></>);
    const scope = { kind: "project", projectId: "inactive" } as const;
    const hookKey = projectKeys.inventory({ scope, harness: "claude", family: "hooks" });
    const mcpKey = projectKeys.inventory({ scope, harness: "claude", family: "mcp" });
    const editKey = projectKeys.edit({ scope, harness: "claude", family: "skills" }, "hooks");
    for (const key of [hookKey, mcpKey, editKey]) queryClient.setQueryData(key, {});
    const linked = await screen.findByRole("button", { name: "Open Alpha Hook in Alpha (Codex CLI)" });
    expect(linked.closest("tr")).toHaveTextContent("User Hook");

    fireEvent.click(screen.getByRole("button", { name: "Unmanage User hook" }));

    const [alpha, beta] = await Promise.all(["Alpha", "Beta"].map((project) =>
      screen.findByRole("button", { name: `Open Stop · 1 in ${project} (Codex CLI)` })));
    expect(alpha.closest("tr")).toBe(beta.closest("tr"));
    expect(alpha.closest("tr")).not.toHaveTextContent("User Hook");
    expect(queryClient.getQueryState(hookKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(mcpKey)?.isInvalidated).toBe(false);
    expect(queryClient.getQueryState(editKey)?.isInvalidated).toBe(false);
    expect(queryClient.getQueryState(projectKeys.registry)?.isInvalidated).toBe(false);
  });

  it.each([
    { missingAlpha: true },
    { failAlpha: true },
    {},
  ])("distinguishes unknown presence from verified absence (%j)", async (options) => {
    load("hooks", options.missingAlpha || options.failAlpha ? undefined : {
      issues: [{ relativePath: ".codex/config.toml", reason: "Invalid configuration" }],
    }, options);
    renderWithAppProviders(<Matrix family="hooks" includeUser />);
    const alpha = await screen.findAllByRole("img", { name: /^Could not verify whether .+ is in Alpha/ });
    expect(alpha[0]).toHaveTextContent("?");
    expect(screen.queryByRole("img", { name: /^User Only is not in Alpha/ })).not.toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Open Alpha Hook in Beta (Codex CLI)" })).toBeVisible();
    if (options.missingAlpha || options.failAlpha) {
      expect(screen.getByRole("img", { name: "User Only is not in Beta" })).toBeVisible();
    } else {
      expect(screen.getByRole("button", { name: "Open Alpha Hook in Alpha (Codex CLI)" })).toBeVisible();
      expect(screen.getByRole("img", { name: "Could not verify whether User Only is in Beta" })).toBeVisible();
    }
  });

  it("keeps the same ID in two columns and opens the exact project's safe metadata", async () => {
    const fetchMock = load("hooks");
    renderWithAppProviders(<Matrix family="hooks" />);
    const beta = await screen.findByRole("button", { name: "Open Alpha Hook in Beta (Codex CLI)" });
    const alpha = screen.getByRole("button", { name: "Open Alpha Hook in Alpha (Codex CLI)" });
    expect(alpha.closest("tr")).toBe(beta.closest("tr"));
    expect(matrixRows()).toHaveLength(2);
    expect(matrixRows()[0]).toHaveTextContent("Alpha Hook");
    expect(matrixRows()[1]).toHaveTextContent("Zebra Hook");

    fireEvent.click(beta);
    const dialog = within(await screen.findByRole("dialog", { name: "Alpha Hook · Project" }));
    expect(dialog.getByText(".codex/config.toml")).toBeVisible();
    expect(dialog.getByText("Observed at Beta")).toBeVisible();
    expect(dialog.getAllByRole("button")).toEqual([dialog.getByRole("button", { name: /^Close/ })]);
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    await waitFor(() => expect(beta).toHaveFocus());

    fireEvent.click(alpha);
    expect(within(await screen.findByRole("dialog")).getByText(".codex/hooks.json")).toBeVisible();
    expect(fetchMock.mock.calls.map(([url]) => String(url)).sort()).toEqual([
      "/api/projects", "/api/projects/alpha/inventory/codex/hooks", "/api/projects/beta/inventory/codex/hooks",
    ]);
  });

  it("searches by display name without losing other projects and sorts by project presence", async () => {
    load("hooks");
    const { rerender } = renderWithAppProviders(<Matrix family="hooks" search="Alpha Hook" />);
    await screen.findByRole("button", { name: "Open Alpha Hook in Beta (Codex CLI)" });
    expect(matrixRows()).toHaveLength(1);
    rerender(<Matrix family="hooks" search="Observed at Beta" />);
    expect(matrixRows()).toHaveLength(1);
    expect(matrixRows()[0]).toHaveTextContent("Alpha Hook");
    expect(screen.getByRole("button", { name: "Open Alpha Hook in Alpha (Codex CLI)" })).toBeVisible();
    rerender(<Matrix family="hooks" />);
    const header = screen.getByRole("button", { name: "Sort by Alpha" });
    fireEvent.click(header);
    expect(header.closest("th")).toHaveAttribute("aria-sort", "descending");
    expect(matrixRows()[0]).toHaveTextContent("Zebra Hook");
    expect(matrixRows()[1]).toHaveTextContent("Alpha Hook");
  });

  it("uses stable IDs to join User rows and blocks write and selection controls even when enabled", async () => {
    load("mcp");
    renderWithAppProviders(<Matrix family="mcp" includeUser />);
    const trigger = await screen.findByRole("button", { name: "Open Alpha Hook in Alpha (Codex CLI)" });
    expect(trigger.closest("tr")).toHaveTextContent("User Hook");
    expect(screen.queryByRole("button", { name: "Alpha Hook" })).not.toBeInTheDocument();
    expect(screen.getAllByRole("button").map((button) => button.getAttribute("aria-label") ?? button.textContent)).toEqual([
      "Sort by Alpha", "Sort by Beta", "Open Alpha Hook in Alpha (Codex CLI)", "Open Alpha Hook in Beta (Codex CLI)",
      "Zebra Hook", "Open Zebra Hook in Beta (Codex CLI)",
    ]);
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(projectFamilyFromSegment("mcp")).toBe("mcp");
  });

  it("shows safe inventory notices without exposing controls for write recovery", async () => {
    load("mcp", { recoveryRequired: true, issues: [{ relativePath: ".codex/config.toml", reason: "Invalid configuration" }] });
    renderWithAppProviders(<Matrix family="mcp" />);
    const notices = within(await screen.findByRole("list", { name: "Project notices" }));
    expect(notices.getAllByText("Invalid configuration", { exact: false })).toHaveLength(2);
    expect(notices.getAllByRole("link")).toHaveLength(2);
    expect(await screen.findByRole("button", { name: "Open Alpha Hook in Beta (Codex CLI)" })).toBeVisible();
    expect(screen.queryByRole("button", { name: /create|install|sync|adopt/i })).not.toBeInTheDocument();
  });
});
