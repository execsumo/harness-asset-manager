
const englishSettingsCopy = {
  title: "Settings",
  subtitle: "Local paths and per-harness discovery.",
  loading: "Loading settings",
  storage: {
    heading: "Local storage",
    locationLockedSubtitle: "Store location is controlled by an environment variable or CLI flag for this run.",
    changeLocation: "Change location",
    storeTitle: "Harness Assets store",
    storeSubtitle: "Canonical copies of harness assets, manifests, and settings live here.",
    deviceTitle: "This device's data",
    deviceSubtitle: "API token, logs, caches, and the store location. Never moved or synced.",
    setup: {
      title: "Choose where your assets live",
      body: (path: string) => `They will be stored in ${path} unless you pick another folder.`,
      keep: "Keep this location",
      choose: "Choose another",
    },
    cacheTitle: "Marketplace cache",
    cacheSubtitle: "Downloaded previews and install bundles.",
    dialog: {
      title: "Change store location",
      description: "Move your portable store to a synced folder (such as ~/hq/harness), or connect this device to an existing synced store.",
      currentPrefix: "Current store:",
      modeLegend: "Action",
      moveLabel: "Move current store here",
      moveHint: "Moves everything in the store into an empty folder and repoints live harness links. This device's token, logs, and caches stay where they are.",
      useLabel: "Switch to an existing store",
      useHint: "Points this device at an existing store folder without copying or deleting files. Run Bootstrap afterwards to restore harness bindings.",
      pathLabel: "Store directory",
      pathPlaceholder: "~/hq/harness",
      useDefault: "Use default",
      createLabel: "Create folder if it does not exist",
      cancel: "Cancel",
      submitMove: "Move store",
      submitUse: "Switch store",
      pending: "Applying...",
      unableToRelocate: "Unable to update store location.",
      movedToast: (path: string, links: number) =>
        `Moved store to ${path} (${links} ${links === 1 ? "link" : "links"} updated).`,
      movedToastWarning: (path: string, warning: string) =>
        `Moved store to ${path}. ${warning}`,
      switchedToast: (path: string, linkable: number) =>
        linkable > 0
          ? `Switched store to ${path}. ${linkable} ${linkable === 1 ? "binding" : "bindings"} ready to bootstrap.`
          : `Switched store to ${path}.`,
    },
  },
  display: {
    heading: "Display",
    skillAgentTagsTitle: "Show agents as tags on Skills",
    skillAgentTagsSubtitle: "List agents in the Skills filter bar and on skill rows. Attaching agents in bulk works either way.",
    unableToUpdate: "Unable to update display settings.",
  },
  harnesses: {
    heading: "Harness roots",
    detectedHeading: "Detected harnesses",
    notDetectedHeading: "Not detected harnesses",
    enableSupport: (label: string) => `Enable ${label} support`,
    saving: "Saving...",
  },
  autoAdopt: {
    heading: "Automatic Adoption",
    enableAll: "Enable all auto-maintenance",
    agents: {
      label: "Repair drifted Agent bindings",
      short: "Repair Drift",
      sub: "Fold an edited harness copy back into the store only when it is provably the only edit.",
    },
    skills: {
      label: "Adopt new local Skills",
      short: "Skills",
      sub: "Adopt equivalent unmanaged Skill folders and replace them with store links.",
    },
    slash_commands: {
      label: "Adopt new slash commands",
      short: "Commands",
      sub: "Adopt equivalent unmanaged command files without overwriting their contents.",
    },
    mcp: {
      label: "Adopt MCP configurations",
      short: "MCP",
      sub: "Adopt only when all observed harness configurations are identical.",
    },
    hooks: {
      label: "Adopt Hooks",
      short: "Hooks",
      sub: "Promote equivalent unmanaged Hooks into the shared manifest.",
    },
    permissions: {
      label: "Adopt Permissions",
      short: "Permissions",
      sub: "Promote equivalent unmanaged deny rules into the shared manifest.",
    },
  },
  errors: {
    unableToLoad: "Unable to load settings.",
    unableToUpdateHarnessSupport: "Unable to update harness support.",
  },
} as const;

export type SettingsCopy = typeof englishSettingsCopy;

export const settingsCopy = englishSettingsCopy;

export function useSettingsCopy(): SettingsCopy {
  return settingsCopy;
}
