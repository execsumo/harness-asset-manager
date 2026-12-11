import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { errorJson, okJson } from "../../../test/fetch";
import { renderWithAppProviders } from "../../../test/render";
import SettingsPage from "./SettingsPage";

const fetchMock = vi.fn();

describe("SettingsPage", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    fetchMock.mockReset();
  });

  it("renders backend-provided local storage paths and auto-adopt matrix", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") {
        return okJson({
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
          autoAdopt: {
            agents: true,
            skills: false,
          },
        });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderWithAppProviders(<SettingsPage />);

    const storeTitle = await screen.findByText("Harness Assets store");
    const storeRow = storeTitle.closest(".settings-row") as HTMLElement;
    expect(storeRow).toHaveTextContent("/tmp/data/harnessam");
    expect(storeRow.querySelector(".settings-row__controls--inline")).toContainElement(
      screen.getByRole("button", { name: "Change location" }),
    );
    expect(screen.queryByText("Skills store")).not.toBeInTheDocument();
    expect(screen.getByText("/tmp/data/harnessam/marketplace")).toBeInTheDocument();
    expect(screen.getByText("Repair Drift")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Enable all auto-maintenance" })).toBeInTheDocument();
  });

  it("still renders the Projects section when /settings fails to load", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") return errorJson("Settings are unavailable.");
      if (url === "/api/projects") return okJson({
        projects: [{ id: "00000000-0000-4000-8000-00000000000a", root: "/example/a", name: "Project A",
          enabledHarnesses: ["claude"], rootStatus: "available" }],
        targets: [],
      });
      if (url === "/api/projects/write-settings") return errorJson("Not found", { status: 404 });
      if (url.endsWith("/recovery")) return okJson({ transactions: [], guidance: null });
      throw new Error(`Unhandled URL ${url}`);
    });

    renderWithAppProviders(<SettingsPage />);

    expect(await screen.findByText("Unable to load settings.")).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: "Projects" })).toBeInTheDocument();
    expect(await screen.findByText("/example/a")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add project" })).toBeEnabled();
  });

  it("groups harnesses by detection status and locks undetected harnesses off", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") {
        return okJson({
          storage: {
            platform: "linux",
            configDir: "/tmp/config",
            dataDir: "/tmp/data",
            stateDir: "/tmp/state",
            storeDir: "/tmp/data",
            defaultStoreDir: "/tmp/data",
            storeConfigPath: "/tmp/config/store.json",
            storeSource: "xdg",
            isCustomStore: false,
            canChangeStore: true,
            changeStoreDisabledReason: null,
            skillsStorePath: "/tmp/data/skills",
            marketplaceCachePath: "/tmp/data/marketplace",
            settingsPath: "/tmp/config/settings.json",
          },
          harnesses: [
            { harness: "codex", label: "Codex", logoKey: null, supportEnabled: true, installed: true, managedLocation: "/tmp/.agents" },
            { harness: "opencode", label: "OpenCode", logoKey: null, supportEnabled: true, installed: false, managedLocation: "/tmp/config/opencode" },
          ],
          autoAdopt: { agents: true, skills: false, slash_commands: false, mcp: false, hooks: false, permissions: false },
          autoAdoptHarnesses: { agents: [], skills: [], slash_commands: [], mcp: [], hooks: [], permissions: [] },
          autoAdoptHarnessOptions: { agents: ["codex"], skills: [], slash_commands: [], mcp: [], hooks: [], permissions: [] },
        });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    const { container } = renderWithAppProviders(<SettingsPage />);

    await screen.findByText("Codex");
    const headings = Array.from(container.querySelectorAll(".settings-maintenance__group-heading"), (heading) => heading.textContent);
    expect(headings).toContain("Detected harnesses");
    expect(headings).toContain("Not detected harnesses");
    expect(container.textContent?.indexOf("Detected harnesses")).toBeLessThan(
      container.textContent?.indexOf("Not detected harnesses") ?? -1,
    );

    const unavailableToggle = screen.getByRole("switch", { name: "Enable OpenCode support" });
    expect(unavailableToggle).not.toBeChecked();
    expect(unavailableToggle).toBeDisabled();
    expect(screen.queryAllByText("Saving...")).toHaveLength(0);
    const harnessRow = unavailableToggle.closest(".settings-maintenance__harness");
    expect(harnessRow).toBeInTheDocument();
    expect(harnessRow?.querySelector(".settings-row__sub")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Repair drifted Agent bindings not supported for OpenCode")).toHaveTextContent("—");
  });

  it("enables all auto-adopt families through the bulk action", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") {
        return okJson({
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
          autoAdopt: { agents: false, skills: false },
          autoAdoptHarnesses: { agents: [], skills: [] },
          autoAdoptHarnessOptions: { agents: [], skills: [] },
        });
      }
      if (url.startsWith("/api/settings/auto-adopt/")) {
        expect(init?.method).toBe("PUT");
        expect(JSON.parse(String(init?.body))).toEqual({ enabled: true });
        return okJson({ ok: true, autoAdopt: { agents: true, skills: true } });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderWithAppProviders(<SettingsPage />);
    fireEvent.click(await screen.findByRole("button", { name: "Enable all auto-maintenance" }));

    await waitFor(() => {
      expect(
        fetchMock.mock.calls.filter(([input]) => {
          const url = typeof input === "string" ? input : input.toString();
          return url.startsWith("/api/settings/auto-adopt/");
        }),
      ).toHaveLength(6);
    });
  });

  it("gives every settings row all three grid children", async () => {
    // .settings-row is `grid-template-columns: 28px minmax(0, 1fr) auto`. A row that
    // omits its icon does not shift left: __body drops into the fixed 28px track and
    // its text overflows a column it can never fill, with the trailing control laid
    // out underneath. That is exactly how the auto-adopt row shipped, so pin the
    // contract rather than the symptom.
    vi.mocked(global.fetch).mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") {
        return okJson({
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
            skillsStorePath: "/tmp/data/harnessam/skills",
            marketplaceCachePath: "/tmp/data/harnessam/marketplace",
            settingsPath: "/tmp/config/harnessam/settings.json",
          },
          harnesses: [],
          autoAdopt: { agents: true, skills: false },
        });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    const { container } = renderWithAppProviders(<SettingsPage />);
    await screen.findByRole("button", { name: "Enable all auto-maintenance" });

    const rows = container.querySelectorAll(".settings-row");
    expect(rows.length).toBeGreaterThan(0);
    rows.forEach((row) => {
      expect(row.children).toHaveLength(3);
      expect(row.children[0]).toHaveClass("settings-row__icon");
      expect(row.children[1]).toHaveClass("settings-row__body");
    });
  });

  it("updates one harness target for an auto-adopt family", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") {
        return okJson({
          storage: {
            platform: "linux",
            configDir: "/tmp/config",
            dataDir: "/tmp/data",
            stateDir: "/tmp/state",
            storeDir: "/tmp/data",
            defaultStoreDir: "/tmp/data",
            storeConfigPath: "/tmp/config/store.json",
            storeSource: "xdg",
            isCustomStore: false,
            canChangeStore: true,
            changeStoreDisabledReason: null,
            skillsStorePath: "/tmp/data/skills",
            marketplaceCachePath: "/tmp/data/marketplace",
            settingsPath: "/tmp/config/settings.json",
          },
          harnesses: [
            { harness: "codex", label: "Codex", logoKey: null, supportEnabled: true, installed: true, managedLocation: "/tmp/.agents" },
          ],
          autoAdopt: {
            agents: true,
            skills: false,
            slash_commands: false,
            mcp: false,
            hooks: false,
            permissions: false,
          },
          autoAdoptHarnesses: {
            agents: [],
            skills: [],
            slash_commands: [],
            mcp: [],
            hooks: [],
            permissions: [],
          },
          autoAdoptHarnessOptions: {
            agents: ["codex"],
            skills: [],
            slash_commands: [],
            mcp: [],
            hooks: [],
            permissions: [],
          },
        });
      }
      if (url === "/api/settings/auto-adopt/agents/harnesses") {
        expect(init?.method).toBe("PUT");
        expect(JSON.parse(String(init?.body))).toEqual({ harnesses: ["codex"] });
        return okJson({ ok: true, autoAdoptHarnesses: { agents: ["codex"] } });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderWithAppProviders(<SettingsPage />);

    const checkbox = await screen.findByRole("checkbox", {
      name: "Repair drifted Agent bindings for Codex",
    });
    fireEvent.click(checkbox);

    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some((call) => {
          const url = typeof call[0] === "string" ? call[0] : call[0].toString();
          return url === "/api/settings/auto-adopt/agents/harnesses";
        }),
      ).toBe(true);
    });
  });

  it("toggles showing agents as tags on the Skills page", async () => {
    let display = { showSkillAgentTags: true };
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") {
        return okJson({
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
          autoAdopt: {},
          display,
        });
      }
      if (url === "/api/settings/display/showSkillAgentTags" && init?.method === "PUT") {
        display = { showSkillAgentTags: JSON.parse(String(init.body)).value };
        return okJson({ ok: true, display });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderWithAppProviders(<SettingsPage />);

    const toggle = await screen.findByRole("switch", { name: "Show agents as tags on Skills" });
    expect(toggle).toHaveAttribute("aria-checked", "true");
    fireEvent.click(toggle);

    await waitFor(() => expect(display.showSkillAgentTags).toBe(false));
    await waitFor(() =>
      expect(screen.getByRole("switch", { name: "Show agents as tags on Skills" })).toHaveAttribute("aria-checked", "false"),
    );
  });

  it("opens ChangeStoreLocationDialog, submits move, closes dialog, and renders toast", async () => {
    let storeDir = "/tmp/data/harnessam";
    let requestBody: unknown = null;
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") {
        return okJson({
          storage: {
            platform: "linux",
            configDir: "/tmp/config/harnessam",
            dataDir: storeDir,
            stateDir: "/tmp/state/harnessam",
            storeDir,
            defaultStoreDir: "/tmp/data/harnessam",
            storeConfigPath: "/tmp/config/harnessam/store.json",
            storeSource: storeDir === "/tmp/data/harnessam" ? "default" : "config",
            isCustomStore: storeDir !== "/tmp/data/harnessam",
            canChangeStore: true,
            changeStoreDisabledReason: null,
            skillsStorePath: `${storeDir}/skills`,
            marketplaceCachePath: "/tmp/state/harnessam/marketplace",
            settingsPath: `${storeDir}/settings.json`,
          },
          harnesses: [],
          autoAdopt: {},
        });
      }
      if (url === "/api/settings/store" && init?.method === "PUT") {
        requestBody = JSON.parse(String(init.body));
        storeDir = "/tmp/hq/harness";
        return okJson({
          ok: true,
          mode: "move",
          previousStoreDir: "/tmp/data/harnessam",
          storeDir,
          repointedLinks: 3,
          failedLinks: [],
          warnings: [],
          bootstrapLinkableCount: 0,
          storage: {
            platform: "linux",
            configDir: "/tmp/config/harnessam",
            dataDir: storeDir,
            stateDir: "/tmp/state/harnessam",
            storeDir,
            defaultStoreDir: "/tmp/data/harnessam",
            storeConfigPath: "/tmp/config/harnessam/store.json",
            storeSource: "config",
            isCustomStore: true,
            canChangeStore: true,
            changeStoreDisabledReason: null,
            skillsStorePath: `${storeDir}/skills`,
            marketplaceCachePath: "/tmp/state/harnessam/marketplace",
            settingsPath: `${storeDir}/settings.json`,
          },
        });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderWithAppProviders(<SettingsPage />);

    fireEvent.click(await screen.findByRole("button", { name: "Change location" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Store directory"), {
      target: { value: "~/hq/harness" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Move store" }));

    await waitFor(() => {
      expect(requestBody).toEqual({ mode: "move", path: "~/hq/harness", create: false });
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(
      await screen.findByText("Moved store to /tmp/hq/harness (3 links updated)."),
    ).toBeInTheDocument();
  });

  it("submits switch mode with create checkbox checked and pre-fills default path on custom stores", async () => {
    let requestBody: unknown = null;
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") {
        return okJson({
          storage: {
            platform: "linux",
            configDir: "/tmp/config/harnessam",
            dataDir: "/tmp/hq/harness",
            stateDir: "/tmp/state/harnessam",
            storeDir: "/tmp/hq/harness",
            defaultStoreDir: "/tmp/data/harnessam",
            storeConfigPath: "/tmp/config/harnessam/store.json",
            storeSource: "config",
            isCustomStore: true,
            canChangeStore: true,
            changeStoreDisabledReason: null,
            skillsStorePath: "/tmp/hq/harness/skills",
            marketplaceCachePath: "/tmp/state/harnessam/marketplace",
            settingsPath: "/tmp/hq/harness/settings.json",
          },
          harnesses: [],
          autoAdopt: {},
        });
      }
      if (url === "/api/settings/store" && init?.method === "PUT") {
        requestBody = JSON.parse(String(init.body));
        return okJson({
          ok: true,
          mode: "use",
          previousStoreDir: "/tmp/hq/harness",
          storeDir: "/tmp/synced/harness",
          repointedLinks: 0,
          failedLinks: [],
          warnings: [],
          bootstrapLinkableCount: 2,
          storage: {
            platform: "linux",
            configDir: "/tmp/config/harnessam",
            dataDir: "/tmp/synced/harness",
            stateDir: "/tmp/state/harnessam",
            storeDir: "/tmp/synced/harness",
            defaultStoreDir: "/tmp/data/harnessam",
            storeConfigPath: "/tmp/config/harnessam/store.json",
            storeSource: "config",
            isCustomStore: true,
            canChangeStore: true,
            changeStoreDisabledReason: null,
            skillsStorePath: "/tmp/synced/harness/skills",
            marketplaceCachePath: "/tmp/state/harnessam/marketplace",
            settingsPath: "/tmp/synced/harness/settings.json",
          },
        });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderWithAppProviders(<SettingsPage />);

    fireEvent.click(await screen.findByRole("button", { name: "Change location" }));

    const input = screen.getByLabelText("Store directory") as HTMLInputElement;
    fireEvent.click(screen.getByRole("button", { name: "Use default" }));
    expect(input.value).toBe("/tmp/data/harnessam");

    fireEvent.click(screen.getByRole("radio", { name: /Switch to an existing store/i }));
    fireEvent.change(input, { target: { value: "~/synced/harness" } });
    fireEvent.click(screen.getByLabelText("Create folder if it does not exist"));
    fireEvent.click(screen.getByRole("button", { name: "Switch store" }));

    await waitFor(() => {
      expect(requestBody).toEqual({
        mode: "use",
        path: "~/synced/harness",
        create: true,
      });
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(
      await screen.findByText("Switched store to /tmp/synced/harness. 2 bindings ready to bootstrap."),
    ).toBeInTheDocument();
  });

  it("keeps dialog open with inline alert when store relocation fails", async () => {
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") {
        return okJson({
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
            skillsStorePath: "/tmp/data/harnessam/skills",
            marketplaceCachePath: "/tmp/state/harnessam/marketplace",
            settingsPath: "/tmp/data/harnessam/settings.json",
          },
          harnesses: [],
          autoAdopt: {},
        });
      }
      if (url === "/api/settings/store" && init?.method === "PUT") {
        return errorJson("destination directory is not empty", {
          status: 409,
          field: "error",
        });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderWithAppProviders(<SettingsPage />);

    fireEvent.click(await screen.findByRole("button", { name: "Change location" }));
    fireEvent.change(screen.getByLabelText("Store directory"), {
      target: { value: "~/occupied" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Move store" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("destination directory is not empty");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("disables Change location and shows reason when canChangeStore is false", async () => {
    const lockedReason = "Store location is controlled by HARNESS_ASSET_MANAGER_STORE_DIR or --store-dir for this process.";
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/settings") {
        return okJson({
          storage: {
            platform: "linux",
            configDir: "/tmp/config/harnessam",
            dataDir: "/tmp/env-store",
            stateDir: "/tmp/state/harnessam",
            storeDir: "/tmp/env-store",
            defaultStoreDir: "/tmp/data/harnessam",
            storeConfigPath: "/tmp/config/harnessam/store.json",
            storeSource: "env",
            isCustomStore: true,
            canChangeStore: false,
            changeStoreDisabledReason: lockedReason,
            skillsStorePath: "/tmp/env-store/skills",
            marketplaceCachePath: "/tmp/state/harnessam/marketplace",
            settingsPath: "/tmp/env-store/settings.json",
          },
          harnesses: [],
          autoAdopt: {},
        });
      }
      throw new Error(`Unhandled URL ${url}`);
    });

    renderWithAppProviders(<SettingsPage />);

    const button = await screen.findByRole("button", { name: "Change location" });
    expect(button).toBeDisabled();
    expect(screen.getByText(lockedReason)).toBeInTheDocument();
  });
});
