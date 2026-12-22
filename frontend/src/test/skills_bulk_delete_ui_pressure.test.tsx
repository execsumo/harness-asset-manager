import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { SkillsWorkspaceSessionProvider } from "../features/skills/model/session";
import SkillsWorkspacePage from "../features/skills/screens/SkillsWorkspacePage";
import { errorJson, okJson } from "./fetch";
import { renderWithAppProviders } from "./render";

function skill(skillRef: string, name: string, managed: boolean, canDelete = true) {
  return {
    skillRef,
    name,
    description: "",
    displayStatus: managed ? "Managed" : "Unmanaged",
    tags: [],
    conformance: [],
    actions: { canManage: !managed, canStopManaging: managed, canDelete },
    cells: [],
  };
}

afterEach(() => vi.unstubAllGlobals());

it("deletes only eligible selected skills, reports a conflict, and lets the user retry it", async () => {
  const managed = skill("shared:managed", "Managed skill", true);
  const local = skill("unmanaged:local", "Local skill", false);
  const protectedSkill = skill("unmanaged:plugin", "Plugin skill", false, false);
  let rows = [managed, local, protectedSkill];
  let conflict = true;
  const attempted: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const deletion = url.match(/\/api\/skills\/([^/]+)\/delete$/);
    if (deletion && init?.method === "POST") {
      const ref = decodeURIComponent(deletion[1]);
      attempted.push(ref);
      if (ref === local.skillRef && conflict) {
        return errorJson("Harness copy is not writable.", { status: 409 });
      }
      rows = rows.filter((row) => row.skillRef !== ref);
      return okJson({ ok: true });
    }
    if (url.includes("/api/skills")) {
      return okJson({
        rows,
        harnessColumns: [],
        summary: { managed: rows.filter((row) => row.displayStatus === "Managed").length, unmanaged: rows.filter((row) => row.displayStatus === "Unmanaged").length },
      });
    }
    return okJson({});
  }));

  renderWithAppProviders(
    <SkillsWorkspaceSessionProvider>
      <SkillsWorkspacePage />
    </SkillsWorkspaceSessionProvider>,
  );

  fireEvent.click(await screen.findByRole("checkbox", { name: "Select all visible skills" }));
  const toolbar = screen.getByRole("toolbar", { name: "Bulk actions" });
  fireEvent.click(within(toolbar).getByRole("button", { name: "Delete 3 selected" }));
  const dialog = screen.getByRole("dialog", { name: "Delete 2 skills?" });
  expect(attempted).toEqual([]);
  fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

  expect(await screen.findByText(/Local skill: Harness copy is not writable\./)).toBeInTheDocument();
  expect(attempted).toEqual([managed.skillRef, local.skillRef]);
  expect(screen.queryByText(managed.name)).not.toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: "Deselect Local skill" })).toBeChecked();
  expect(screen.getByText(protectedSkill.name)).toBeInTheDocument();

  conflict = false;
  fireEvent.click(within(screen.getByRole("toolbar", { name: "Bulk actions" })).getByRole("button", { name: "Delete 2 selected" }));
  const retryDialog = screen.getByRole("dialog", { name: "Delete 1 local skill?" });
  fireEvent.click(within(retryDialog).getByRole("button", { name: "Delete" }));
  // The toast is committed after the mutation settles and the list refetches, so it
  // can land a tick after the row disappears. Await it instead of racing the render.
  expect(await screen.findByText("Deleted 1 skill.")).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByText(local.name)).not.toBeInTheDocument());
  expect(attempted).toEqual([managed.skillRef, local.skillRef, local.skillRef]);
  expect(screen.queryByText(/Harness copy is not writable/)).not.toBeInTheDocument();
});
