const familyNoun = { skills: "skill", agents: "agent", slash_commands: "slash command" } as const;

const englishProjectsCopy = {
  columns: {
    sortBy: (name: string) => `Sort by ${name}`,
    headerTooltip: (name: string, root: string) => `${name} — ${root}`,
    openCopy: (slug: string, project: string, harness: string) => `Open ${slug} in ${project} (${harness})`,
    install: (slug: string, project: string) => `Install ${slug} into ${project}`,
    installTooltip: (project: string) => `Install into ${project}`,
    notInProject: (slug: string, project: string) => `${slug} is not in ${project}`,
    writesOff: "Project writes are off — enable in Settings → Projects",
    unreadable: (project: string) => `${project} can't take installs until its assets load and any recovery is done`,
    loading: (project: string) => `Loading ${project}`,
    unavailable: (project: string, reason: string) => `${project}: ${reason}`,
    noHarness: (project: string) => `No enabled harness in ${project} supports this asset type`,
    projectOnly: "Project only",
    projectOnlyDescription: (projects: string[]) => `In ${projects.join(", ")}`,
    importToUser: "Import to User",
    importFrom: (slug: string, project: string, harness: string) => `Import to User: ${slug} from ${project} (${harness})`,
    importSettings: "Import settings",
    importsOff: "Check Imports to User in Settings to copy this asset into your User library.",
  },
  notices: {
    label: "Project notices",
    unavailable: (project: string, reason: string) => `${project}: ${reason}.`,
    loadFailed: (project: string, harness: string) => `${project} · ${harness}: could not load project assets.`,
    recovery: (project: string) => `${project} has an interrupted change. Review it in Settings → Projects before changing project files.`,
    issues: (project: string, count: number) =>
      `${project}: ${count} ${count === 1 ? "path was" : "paths were"} skipped.`,
    retry: "Try again",
    openSettings: "Open Settings → Projects",
  },
  configs: {
    keys: (count: number) => (count === 0 ? "—" : String(count)),
    status: "Project",
    open: "Open",
    openLabel: (project: string, harness: string) => `Open ${project} ${harness} preferences`,
  },
  create: {
    title: (family: "skills" | "agents" | "slash_commands") => `New Project ${familyNoun[family]}`,
    label: (family: "skills" | "agents" | "slash_commands", project: string) => `New ${familyNoun[family]} in ${project}`,
  },
  install: {
    title: (slug: string) => `Install ${slug}`,
    harness: "Destination harness",
  },
  settings: {
    heading: "Projects",
    add: "Add project",
    empty: "No projects registered yet.",
    loading: "Loading projects…",
    loadFailed: "Could not load projects.",
    retry: "Try again",
    noHarnesses: "No harnesses enabled",
    harnessesLabel: (names: string[]) => (names.length ? `Enabled harnesses: ${names.join(", ")}` : "No harnesses enabled"),
    edit: "Edit",
    editLabel: (name: string) => `Edit ${name}`,
    relink: "Relink",
    relinkLabel: (name: string) => `Relink ${name}`,
    unregister: "Unregister",
    unregisterLabel: (name: string) => `Unregister ${name}`,
    unregisterTitle: (name: string) => `Unregister ${name}?`,
    unregisterDescription: "This removes the local registration. The checkout and User assets stay on disk.",
    unregisterPending: "Unregistering project",
    changeFailed: "Could not change the project registry.",
    added: (name: string) => `Added ${name}`,
  },
  writes: {
    heading: "Project writes",
    subtitle: "Control how HAM copies or changes project assets on this device.",
    checking: "Checking project write settings…",
    saving: "Saving…",
    saveFailed: "Could not save the import setting. Try again.",
    unavailableVersion: "Project write settings are unavailable in this version of HAM.",
    retry: "Check again",
    on: "On",
    off: "Off",
    restart: "Restart required",
    unavailable: "Unavailable",
    restartCommand: "ham stop && ham start",
    copy: (command: string) => `Copy ${command}`,
    copied: "Command copied",
    copyFailed: "Could not copy the command.",
    capabilities: {
      transfers: {
        title: "Asset transfers",
        description: "Create, edit, install, update, and resync asset files in project checkouts.",
      },
      userImports: {
        title: "Imports to User",
        description: "Copy a project asset into the User library.",
      },
      preferenceCopies: {
        title: "Preference copies",
        description: "Edit supported project preferences and copy them between User and projects.",
      },
    },
  },
} as const;

export type ProjectsCopy = typeof englishProjectsCopy;

export const projectsCopy = englishProjectsCopy;

export function useProjectsCopy(): ProjectsCopy {
  return englishProjectsCopy;
}
