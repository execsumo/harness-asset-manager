import { useEffect, useMemo, useState } from "react";

import { userStoreWriteError } from "../../../api/snapshot";
import type { MultiSelectAction } from "../../../components/BulkActionBar";
import { useToast } from "../../../components/Toast";
import { useAssetWorkspace } from "../../projects/workspace";
import {
  useCreateSlashCommandMutation,
  useDeleteSlashCommandMutation,
  useImportSlashCommandMutation,
  useResolveSlashCommandReviewMutation,
  useSlashCommandsQuery,
  useSyncSlashCommandMutation,
  useUpdateSlashCommandMutation,
} from "../api/queries";
import type {
  SlashCommandDto,
  SlashCommandReviewDto,
  SlashReviewAction,
  SlashTargetDto,
  SlashTargetId,
} from "../api/types";
import { filterSlashCommands, filterSlashReviewRows, primaryReviewAction, reviewKey, slashCommandInventoryEntries, syncedTargetIds } from "./selectors";

export function useSlashCommandsController() {
  const { scope } = useAssetWorkspace();
  const query = useSlashCommandsQuery(true);
  const createMutation = useCreateSlashCommandMutation();
  const updateMutation = useUpdateSlashCommandMutation();
  const syncMutation = useSyncSlashCommandMutation();
  const deleteMutation = useDeleteSlashCommandMutation();
  const importMutation = useImportSlashCommandMutation();
  const resolveMutation = useResolveSlashCommandReviewMutation();
  const { toast } = useToast();

  const [search, setSearch] = useState("");
  const [formMode, setFormMode] = useState<"create" | "edit" | null>(null);
  const [editReview, setEditReview] = useState<{ command: SlashCommandDto; userStoreRevision?: string | null } | null>(null);
  const editingCommand = editReview?.command ?? null;
  const [actionError, setActionError] = useState("");
  const [pendingTargetKey, setPendingTargetKey] = useState<string | null>(null);
  const [checkedNames, setCheckedNames] = useState<Set<string>>(() => new Set());
  const [bulkPending, setBulkPending] = useState<MultiSelectAction | null>(null);
  const [deleteCommand, setDeleteCommand] = useState<SlashCommandDto | null>(null);
  const [selectedCommandName, setSelectedCommandName] = useState<string | null>(null);
  const [savedCommandSnapshot, setSavedCommandSnapshot] = useState<SlashCommandDto | null>(null);
  const [selectedReviewRef, setSelectedReviewRef] = useState<string | null>(null);

  useEffect(() => {
    setSelectedCommandName(null);
    setSavedCommandSnapshot(null);
    setEditReview(null);
    setFormMode(null);
  }, [scope]);

  const data = query.data;
  const listSelectedCommand = useMemo(
    () =>
      selectedCommandName
        ? data?.commands.find((command) => command.name === selectedCommandName) ?? null
        : null,
    [data?.commands, selectedCommandName],
  );
  const selectedCommand =
    selectedCommandName && savedCommandSnapshot?.name === selectedCommandName
      ? savedCommandSnapshot
      : listSelectedCommand;
  const commands = useMemo(
    () => filterSlashCommands(data?.commands ?? [], search),
    [data?.commands, search],
  );
  const allReviewRows = useMemo(() => data?.reviewCommands ?? [], [data?.reviewCommands]);
  const reviewRows = useMemo(() => filterSlashReviewRows(allReviewRows, search), [allReviewRows, search]);
  const selectedReviewRow = useMemo(
    () => allReviewRows.find((row) => row.reviewRef === selectedReviewRef) ?? null,
    [allReviewRows, selectedReviewRef],
  );
  const selectedCanonicalCommand = useMemo(
    () =>
      selectedReviewRow?.commandExists
        ? data?.commands.find((command) => command.name === selectedReviewRow.name) ?? null
        : null,
    [data?.commands, selectedReviewRow],
  );
  const eligibleImportRows = allReviewRows.filter((row) => row.actions.includes("import") && !row.error);
  const pendingReviewKey =
    importMutation.isPending && importMutation.variables
      ? reviewKey(importMutation.variables.target, importMutation.variables.name, "import")
      : resolveMutation.isPending && resolveMutation.variables
        ? reviewKey(resolveMutation.variables.target, resolveMutation.variables.name, resolveMutation.variables.action)
        : null;
  const pendingName = syncMutation.isPending
    ? syncMutation.variables?.name ?? null
    : updateMutation.isPending
      ? updateMutation.variables?.name ?? null
      : deleteMutation.isPending
        ? deleteMutation.variables?.name ?? null
        : null;
  const pendingTarget = pendingName ? pendingTargetKey?.split(":")[1] ?? null : null;
  const formPending = createMutation.isPending || updateMutation.isPending;

  useEffect(() => {
    if (!savedCommandSnapshot) return;
    const listCommand = data?.commands.find((command) => command.name === savedCommandSnapshot.name);
    if (
      listCommand &&
      listCommand.description === savedCommandSnapshot.description &&
      listCommand.prompt === savedCommandSnapshot.prompt
    ) {
      setSavedCommandSnapshot(null);
    }
  }, [data?.commands, savedCommandSnapshot]);

  function openCreate(): void {
    setSelectedCommandName(null);
    setSavedCommandSnapshot(null);
    setEditReview(null);
    setFormMode("create");
  }

  function closeForm(): void {
    setEditReview(null);
    setFormMode(null);
  }

  function openDetail(command: SlashCommandDto): void {
    setActionError("");
    setSelectedCommandName(command.name);
    setSelectedReviewRef(null);
    setSavedCommandSnapshot(null);
    setEditReview(null);
    setFormMode(null);
  }

  function closeDetail(): void {
    setSelectedCommandName(null);
    setSavedCommandSnapshot(null);
  }

  function openReviewDetail(row: SlashCommandReviewDto): void {
    setActionError("");
    setSelectedReviewRef(row.reviewRef);
    setSelectedCommandName(null);
  }

  function closeReviewDetail(): void {
    setActionError("");
    setSelectedReviewRef(null);
  }

  async function handleReviewAction(
    row: SlashCommandReviewDto,
    action = primaryReviewAction(row),
  ): Promise<boolean> {
    if (!action) return false;
    setActionError("");
    try {
      if (action === "import") {
        await importMutation.mutateAsync({ target: row.target, name: row.name });
      } else {
        await resolveMutation.mutateAsync({ target: row.target, name: row.name, action });
      }
      toast(reviewSuccessMessage(action));
      return true;
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Unable to update slash command review item.");
      return false;
    }
  }

  async function handleImportAll(): Promise<void> {
    if (eligibleImportRows.length === 0) return;
    setActionError("");
    const results = await Promise.allSettled(
      eligibleImportRows.map((row) => importMutation.mutateAsync({ target: row.target, name: row.name })),
    );
    const failures = results.filter((result) => result.status === "rejected");
    if (failures.length > 0) {
      setActionError(`${failures.length} slash command adoption${failures.length === 1 ? "" : "s"} failed.`);
    } else {
      toast("Slash commands adopted");
    }
  }

  function openEdit(command: SlashCommandDto): void {
    setActionError("");
    setSelectedCommandName(null);
    setEditReview({ command, userStoreRevision: command === listSelectedCommand ? data?.userStoreRevision : null });
    setFormMode("edit");
  }

  async function handleSubmit(value: {
    name: string;
    description: string;
    prompt: string;
    targets: SlashTargetId[];
  }): Promise<void> {
    setActionError("");
    if (formMode === "edit" && !editReview) {
      setActionError("Reopen the User command before saving.");
      return;
    }
    try {
      const result =
        formMode === "edit" && editReview
          ? await updateMutation.mutateAsync({
              name: editReview.command.name,
              userStoreRevision: editReview.userStoreRevision,
              body: {
                description: value.description,
                prompt: value.prompt,
                targets: value.targets,
              },
            })
          : await createMutation.mutateAsync(value);
      const savedCommand = commandSnapshotFromSubmit(
        result,
        formMode === "edit" && editingCommand ? editingCommand.name : value.name.trim(),
        value,
      );
      setSavedCommandSnapshot(savedCommand);
      setSelectedCommandName(savedCommand.name);
      setFormMode(null);
      setEditReview(null);
      toast(result.ok ? "Slash command saved" : "Saved with sync warnings");
    } catch (error) {
      setActionError(userStoreWriteError(error, "Unable to save slash command."));
    }
  }

  async function handleToggleTarget(command: SlashCommandDto, target: SlashTargetDto): Promise<void> {
    setActionError("");
    setPendingTargetKey(`${command.name}:${target.id}`);
    const syncedTargets = Array.from(syncedTargetIds(command)) as SlashTargetId[];
    const isEnabled = syncedTargets.includes(target.id);
    const nextTargets = isEnabled
      ? syncedTargets.filter((item) => item !== target.id)
      : [...syncedTargets, target.id];
    try {
      const result = await syncMutation.mutateAsync({
        name: command.name,
        body: { targets: nextTargets },
      });
      toast(
        result.ok
          ? `${target.label} ${isEnabled ? "disabled" : "enabled"}`
          : "Sync finished with warnings",
      );
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Unable to update sync target.");
    } finally {
      setPendingTargetKey(null);
    }
  }

  function handleToggleChecked(name: string): void {
    setCheckedNames((current) => {
      const next = new Set(current);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  }

  async function runBulkAction(
    action: MultiSelectAction,
    selectedNames: readonly string[],
    task: (name: string) => Promise<unknown>,
    successMessage: string,
    failureMessage: string,
  ): Promise<boolean> {
    const names = Array.from(new Set(selectedNames)).filter((name) =>
      data?.commands.some((command) => command.name === name),
    );
    if (names.length === 0) return false;
    setBulkPending(action);
    setActionError("");
    try {
      const results = await Promise.allSettled(names.map((name) => task(name)));
      const failures = results
        .map((result, index) => ({ name: names[index], result }))
        .filter((item) => item.result.status === "rejected");
      if (failures.length > 0) {
        setActionError(
          failures
            .map((failure) => {
              const reason = (failure.result as PromiseRejectedResult).reason;
              return `${failure.name}: ${reason instanceof Error ? reason.message : String(reason)}`;
            })
            .join("; "),
        );
        return false;
      }
      setCheckedNames(new Set());
      toast(successMessage);
      return true;
    } catch {
      setActionError(failureMessage);
      return false;
    } finally {
      setBulkPending(null);
    }
  }

  function selectedNamesFallback(): string[] {
    return Array.from(checkedNames);
  }

  async function handleBulkEnableAll(selectedNames = selectedNamesFallback()): Promise<boolean> {
    if (!data) return false;
    const targets = data.targets.filter((target) => target.enabled).map((target) => target.id);
    return runBulkAction(
      "enable-all",
      selectedNames,
      (name) => syncMutation.mutateAsync({ name, body: { targets } }),
      "Slash commands enabled",
      "Unable to enable slash commands.",
    );
  }

  async function handleBulkDisableAll(selectedNames = selectedNamesFallback()): Promise<boolean> {
    return runBulkAction(
      "disable-all",
      selectedNames,
      (name) => syncMutation.mutateAsync({ name, body: { targets: [] } }),
      "Slash commands disabled",
      "Unable to disable slash commands.",
    );
  }

  async function handleBulkEnableHarness(
    harness: SlashTargetId,
    selectedNames = selectedNamesFallback(),
  ): Promise<boolean> {
    return runBulkAction(
      "enable-all",
      selectedNames,
      (name) => {
        const command = data?.commands.find((candidate) => candidate.name === name);
        if (!command) return Promise.resolve();
        const targets = new Set(syncedTargetIds(command));
        targets.add(harness);
        return syncMutation.mutateAsync({ name, body: { targets: Array.from(targets) as SlashTargetId[] } });
      },
      "Slash commands enabled",
      "Unable to enable slash commands.",
    );
  }

  async function handleBulkDisableHarness(
    harness: SlashTargetId,
    selectedNames = selectedNamesFallback(),
  ): Promise<boolean> {
    return runBulkAction(
      "disable-all",
      selectedNames,
      (name) => {
        const command = data?.commands.find((candidate) => candidate.name === name);
        if (!command) return Promise.resolve();
        const targets = Array.from(syncedTargetIds(command)).filter((target) => target !== harness) as SlashTargetId[];
        return syncMutation.mutateAsync({ name, body: { targets } });
      },
      "Slash commands disabled",
      "Unable to disable slash commands.",
    );
  }

  async function handleBulkDelete(selectedNames = selectedNamesFallback()): Promise<boolean> {
    return runBulkAction(
      "delete",
      selectedNames,
      (name) => deleteMutation.mutateAsync({ name }),
      "Slash commands deleted",
      "Unable to delete slash commands.",
    );
  }

  async function executeDeleteCommand(): Promise<void> {
    if (!deleteCommand) return;
    setActionError("");
    try {
      const result = await deleteMutation.mutateAsync({ name: deleteCommand.name });
      if (!result.ok) {
        setActionError("Delete blocked by changed managed command files.");
        return;
      }
      setDeleteCommand(null);
      setSelectedCommandName(null);
      setSavedCommandSnapshot(null);
      setCheckedNames((current) => {
        const next = new Set(current);
        next.delete(deleteCommand.name);
        return next;
      });
      toast("Slash command deleted");
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Unable to delete slash command.");
    }
  }

  return {
    actionError,
    bulkPending,
    checkedNames,
    commands,
    entries: slashCommandInventoryEntries(data),
    data,
    deleteCommand,
    deletePending: deleteMutation.isPending,
    editingCommand,
    formMode,
    formPending,
    pendingName,
    pendingTarget,
    query,
    reviewRows,
    search,
    selectedCommand,
    userStoreRevision: selectedCommand === listSelectedCommand ? data?.userStoreRevision : null,
    selectedCanonicalCommand,
    selectedReviewRef,
    selectedReviewRow,
    eligibleImportRows,
    importAllPending: importMutation.isPending,
    pendingReviewKey,
    setActionError,
    setCheckedNames,
    setDeleteCommand,
    closeForm,
    setSearch,
    executeDeleteCommand,
    handleBulkDelete,
    handleBulkDisableAll,
    handleBulkEnableAll,
    handleBulkEnableHarness,
    handleBulkDisableHarness,
    handleSubmit,
    handleToggleChecked,
    handleToggleTarget,
    closeDetail,
    closeReviewDetail,
    handleImportAll,
    handleReviewAction,
    openCreate,
    openDetail,
    openReviewDetail,
    openEdit,
  };
}

export type SlashCommandsController = ReturnType<typeof useSlashCommandsController>;

function commandSnapshotFromSubmit(
  result: { command: SlashCommandDto | null; sync: SlashCommandDto["syncTargets"] },
  fallbackName: string,
  value: {
    description: string;
    prompt: string;
  },
): SlashCommandDto {
  return result.command ?? {
    name: fallbackName,
    description: value.description,
    prompt: value.prompt,
    syncTargets: result.sync,
  };
}

function reviewSuccessMessage(action: SlashReviewAction): string {
  if (action === "restore_managed") return "Slash command restored";
  if (action === "adopt_target") return "Slash command adopted";
  if (action === "remove_binding") return "Slash command binding removed";
  return "Slash command adopted";
}
