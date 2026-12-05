import { userStoreWriteError } from "../../../../api/snapshot";
import { useUserSnapshot } from "../../../projects/workspace";
import { UserScopeBadge } from "../../../projects/UserScopeBadge";
import { tagIdentity } from "../../../../components/tags/tag-identity";
import { useEffect, useId, useMemo, useState } from "react";
import { Loader2, Star, Trash2 } from "lucide-react";

import { DetailBindingIdentity } from "../../../../components/detail/DetailBindingIdentity";
import { DetailHeader } from "../../../../components/detail/DetailHeader";
import { DetailSection } from "../../../../components/detail/DetailSection";
import { DetailTags } from "../../../../components/detail/DetailTags";
import { ErrorBanner } from "../../../../components/ErrorBanner";
import { ConfirmActionDialog } from "../../../../components/ConfirmActionDialog";
import { DetailActionFooter } from "../../../../components/detail/DetailActionFooter";
import { DocumentSection } from "../../../../components/detail/editing/DocumentSection";
import {
  FrontmatterEditor,
  parseFrontmatterFromYaml,
  serializeFrontmatterToYaml,
  type KnownFieldConfig,
  type OtherFrontmatterEntry,
} from "../../../../components/detail/editing/FrontmatterEditor";
import { useToast } from "../../../../components/Toast";
import { UiTooltip } from "../../../../components/ui/UiTooltip";
import { UiTooltipTriggerBoundary } from "../../../../components/ui/UiTooltipTriggerBoundary";
import {
  useSetSlashCommandTagsMutation,
  useSetSlashCommandArchivedMutation,
  useUnmanageSlashCommandMutation,
  useUpdateSlashCommandMutation,
} from "../../api/queries";
import type {
  SlashCommandDto,
  SlashTargetDto,
} from "../../api/types";
import { useSlashCommandsCopy, type SlashCommandsCopy } from "../../i18n";
import { syncedTargetIds } from "../../model/selectors";

interface SlashCommandDetailViewProps {
  command: SlashCommandDto;
  userStoreRevision?: string | null;
  knownTags?: string[];
  targets: SlashTargetDto[];
  pendingName: string | null;
  pendingTarget: string | null;
  onClose: () => void;
  onDelete: (command: SlashCommandDto) => void;
  onToggleTarget: (command: SlashCommandDto, target: SlashTargetDto) => void;
}

export function SlashCommandDetailView({
  command,
  userStoreRevision,
  knownTags,
  targets,
  pendingName,
  pendingTarget,
  onClose,
  onDelete,
  onToggleTarget,
}: SlashCommandDetailViewProps) {
  const headingId = useId();
  const snapshot = useUserSnapshot();
  const copy = useSlashCommandsCopy();
  const { toast } = useToast();
  const updateMutation = useUpdateSlashCommandMutation();
  const unmanageMutation = useUnmanageSlashCommandMutation();
  const setTagsMutation = useSetSlashCommandTagsMutation();
  const [removeDialogOpen, setRemoveDialogOpen] = useState(false);
  const [archiveDialogOpen, setArchiveDialogOpen] = useState(false);
  const archiveMutation = useSetSlashCommandArchivedMutation();

  const commandPending = pendingName === command.name;
  const enabledTargetIds = useMemo(() => syncedTargetIds(command), [command]);

  const hasEnabledTargets = enabledTargetIds.size > 0;
  const isRemoveBlocked = !hasEnabledTargets || unmanageMutation.isPending || commandPending;
  const removeTooltip = !hasEnabledTargets
    ? "Enable at least one harness before removing this command from Harness Asset Manager."
    : "Removes this command from the Harness Asset Manager store and restores local copies only for the harnesses that are currently enabled.";

  const handleUnmanage = async () => {
    try {
      const promise = unmanageMutation.mutateAsync({ name: command.name });
      setRemoveDialogOpen(false);
      onClose();
      await promise;
      toast("Slash command removed from Harness Asset Manager");
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Failed to remove slash command from Harness Asset Manager");
      setRemoveDialogOpen(false);
    }
  };

  const isStarred = (command.tags || []).some((t) => tagIdentity(t) === "starred");

  const handleToggleStar = async () => {
    const nextTags = isStarred
      ? (command.tags || []).filter((t) => tagIdentity(t) !== "starred")
      : ["starred", ...(command.tags || []).filter((t) => tagIdentity(t) !== "starred")];
    try {
      await setTagsMutation.mutateAsync({
        name: command.name,
        tags: nextTags,
      });
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Failed to toggle star.");
    }
  };

  const handleAddTag = async (newTag: string) => {
    const nextTags = [...(command.tags || []), newTag];
    await setTagsMutation.mutateAsync({
      name: command.name,
      tags: nextTags,
    });
  };

  const handleRemoveTag = async (tagToRemove: string) => {
    const nextTags = (command.tags || []).filter(
      (t) => t.toLowerCase() !== tagToRemove.toLowerCase(),
    );
    await setTagsMutation.mutateAsync({
      name: command.name,
      tags: nextTags,
    });
  };

  // Frontmatter & Document editing state
  const [reviewed, setReviewed] = useState<{ command: SlashCommandDto; userStoreRevision?: string | null } | null>({ command, userStoreRevision });
  const editBaseline = reviewed?.command ?? command;

  const initialOtherEntries = useMemo<OtherFrontmatterEntry[]>(() => {
    return (editBaseline.metadata || []).map((m, idx) => ({
      id: `entry-${idx}-${m.key}`,
      key: m.key,
      value: m.value,
    }));
  }, [editBaseline.metadata]);

  const [frontmatterMode, setFrontmatterMode] = useState<"structured" | "raw">("structured");
  const [description, setDescription] = useState(command.description);
  const [prompt, setPrompt] = useState(command.prompt);
  const [otherEntries, setOtherEntries] = useState<OtherFrontmatterEntry[]>(initialOtherEntries);
  const [rawYaml, setRawYaml] = useState("");
  const [initialRawYaml, setInitialRawYaml] = useState("");
  const [saveError, setSaveError] = useState<string | null>(null);
  const [discardDialogOpen, setDiscardDialogOpen] = useState(false);

  const knownFields: KnownFieldConfig[] = useMemo(
    () => [
      {
        key: "name",
        label: "Name (Immutable)",
        value: command.name,
        onChange: () => {},
        disabled: true,
      },
      {
        key: "description",
        label: "Description",
        value: description,
        onChange: setDescription,
      },
    ],
    [command.name, description],
  );

  const isDirty = useMemo(() => {
    if (frontmatterMode === "raw" && rawYaml !== initialRawYaml) return true;
    if (description !== editBaseline.description) return true;
    if (prompt !== editBaseline.prompt) return true;

    if (otherEntries.length !== initialOtherEntries.length) return true;
    for (let i = 0; i < otherEntries.length; i++) {
      if (
        otherEntries[i].key !== initialOtherEntries[i].key ||
        otherEntries[i].value !== initialOtherEntries[i].value
      ) {
        return true;
      }
    }
    return false;
  }, [frontmatterMode, rawYaml, initialRawYaml, description, prompt, otherEntries, editBaseline, initialOtherEntries]);

  useEffect(() => {
    if (reviewed?.command === command && reviewed?.userStoreRevision === userStoreRevision) return;
    const sameAsset = reviewed?.command.name === command.name;
    // The command and its inventory revision must advance together, only between drafts.
    if (snapshot && sameAsset && (isDirty || frontmatterMode === "raw")) return;
    setReviewed({ command, userStoreRevision });
    if (sameAsset && isDirty) return;
    setDescription(command.description);
    setPrompt(command.prompt);
    setOtherEntries(
      (command.metadata || []).map((m, idx) => ({
        id: `entry-${idx}-${m.key}`,
        key: m.key,
        value: m.value,
      })),
    );
    setSaveError(null);
  }, [command, reviewed, isDirty, frontmatterMode, snapshot, userStoreRevision]);

  const handleFrontmatterModeChange = (mode: "structured" | "raw") => {
    if (mode === "raw") setInitialRawYaml(serializeFrontmatterToYaml(knownFields, otherEntries));
    setFrontmatterMode(mode);
  };

  const handleCancelEdit = () => {
    setReviewed(null);
    setSaveError(null);
    setFrontmatterMode("structured");
  };

  const handleSaveDocument = async () => {
    setSaveError(null);

    let finalDesc = description;
    let finalOther = otherEntries;

    if (frontmatterMode === "raw") {
      const parsed = parseFrontmatterFromYaml(rawYaml, ["name", "description"]);
      if (parsed.error) {
        setSaveError(parsed.error);
        return;
      }
      finalDesc = parsed.known.description ?? description;
      finalOther = parsed.other;
      setDescription(finalDesc);
      setOtherEntries(finalOther);
    }

    if (!finalDesc.trim()) {
      setSaveError("Description cannot be empty.");
      return;
    }

    const metadataPayload = finalOther
      .filter((e) => e.key.trim().length > 0)
      .map((e) => ({ key: e.key.trim(), value: e.value }));

    try {
      const result = await updateMutation.mutateAsync({
        name: command.name,
        userStoreRevision: reviewed?.userStoreRevision,
        body: {
          description: finalDesc.trim(),
          prompt: prompt,
          preserveTargets: true,
          metadata: metadataPayload,
        },
      });
      if (result.ok) {
        toast(copy.detail.savedSuccess(command.name));
      } else {
        const warnings = result.sync
          .filter(({ status }) => status === "blocked_manual_file" || status === "blocked_modified_file" || status === "failed")
          .map(({ target, status }) => {
            const label = targets.find(({ id }) => id === target)?.label ?? target;
            return status === "failed" ? copy.detail.syncFailed(label) : copy.detail.syncSkipped(label);
          });
        toast(copy.detail.savedWithSyncWarnings(command.name, warnings));
      }
      setFrontmatterMode("structured");
      if (snapshot) setReviewed(null);
    } catch (err) {
      setSaveError(userStoreWriteError(err, "Failed to save slash command."));
    }
  };

  const handleRequestClose = () => {
    if (isDirty) {
      setDiscardDialogOpen(true);
    } else {
      onClose();
    }
  };

  return (
    <>
      <div className="slash-command-detail-shell__chrome">
        <DetailHeader
          utility={<UserScopeBadge destination />}
          title={<h2 id={headingId} className="skill-detail__title">{command.name}</h2>}
          titleAction={
            <button
              type="button"
              className={`skill-star-btn ${isStarred ? "skill-star-btn--active" : ""}`}
              aria-label={isStarred ? `Unstar ${command.name}` : `Star ${command.name}`}
              onClick={handleToggleStar}
            >
              <Star
                size={18}
                className={`skill-star-icon ${isStarred ? "skill-star-icon--filled" : ""}`}
              />
            </button>
          }
          closeLabel={copy.detail.close}
          onClose={handleRequestClose}
        />
        {saveError ? (
          <ErrorBanner message={saveError} onDismiss={() => setSaveError(null)} />
        ) : null}
      </div>

      <div className="slash-command-detail-shell__body ui-scrollbar" aria-labelledby={headingId}>
        <div className="detail-sheet__body">
          <DetailSection heading="Tags">
            <DetailTags
              tags={command.tags || []}
              knownTags={knownTags}
              canEdit={true}
              onAddTag={handleAddTag}
              onRemoveTag={handleRemoveTag}
              disabled={setTagsMutation.isPending}
            />
          </DetailSection>

          <DocumentSection
            title={copy.detail.document}
            editFrontmatter={(
              <FrontmatterEditor
                knownFields={knownFields}
                otherEntries={otherEntries}
                onChangeOtherEntries={setOtherEntries}
                rawYaml={rawYaml}
                onChangeRawYaml={setRawYaml}
                mode={frontmatterMode}
                onModeChange={handleFrontmatterModeChange}
                validationError={null}
                disabled={updateMutation.isPending}
              />
            )}
            bodyValue={prompt}
            onBodyChange={setPrompt}
            bodyLabel="Prompt Body"
            bodyPlaceholder="Prompt content..."
            isDirty={isDirty}
            isSaving={updateMutation.isPending}
            saveDisabled={!description.trim() || !prompt.trim()}
            onSave={handleSaveDocument}
            onCancel={handleCancelEdit}
            saveLabel={copy.detail.save}
            cancelLabel={copy.detail.cancel}
            unsavedLabel={copy.detail.unsavedChanges}
          />

          <HarnessesSection
            command={command}
            targets={targets}
            enabledTargetIds={enabledTargetIds}
            commandPending={commandPending}
            pendingTarget={pendingTarget}
            onToggleTarget={onToggleTarget}
            copy={copy}
          />
        </div>
      </div>

      <DetailActionFooter ariaLabel={copy.detail.actionsAria}>
        <button type="button" className="action-pill action-pill--md" disabled={archiveMutation.isPending} onClick={() => command.archived ? void archiveMutation.mutateAsync({ name: command.name, archived: false }).catch((error: unknown) => toast(error instanceof Error ? error.message : "Could not unarchive command")) : setArchiveDialogOpen(true)}>{command.archived ? "Unarchive" : "Archive"}</button>
        {isRemoveBlocked ? (
          <UiTooltipTriggerBoundary
            content={removeTooltip}
            contentClassName="ui-popup--tooltip--hint"
            align="end"
          >
            <button
              type="button"
              className="action-pill action-pill--md"
              disabled={isRemoveBlocked}
              onClick={() => setRemoveDialogOpen(true)}
            >
              {unmanageMutation.isPending ? (
                <Loader2 size={14} className="animate-spin" aria-hidden="true" />
              ) : null}
              Remove from HarnessAM
            </button>
          </UiTooltipTriggerBoundary>
        ) : (
          <UiTooltip content={removeTooltip} contentClassName="ui-popup--tooltip--hint" align="end">
            <button
              type="button"
              className="action-pill action-pill--md"
              disabled={isRemoveBlocked}
              onClick={() => setRemoveDialogOpen(true)}
            >
              {unmanageMutation.isPending ? (
                <Loader2 size={14} className="animate-spin" aria-hidden="true" />
              ) : null}
              Remove from HarnessAM
            </button>
          </UiTooltip>
        )}

        <button
          type="button"
          className="action-pill action-pill--md action-pill--danger"
          disabled={commandPending || unmanageMutation.isPending}
          onClick={() => onDelete(command)}
        >
          <Trash2 size={13} aria-hidden="true" />
          {copy.detail.delete}
        </button>
      </DetailActionFooter>

      <ConfirmActionDialog open={archiveDialogOpen} title="Archive slash command?" description="This removes its harness bindings while keeping its content and tags." confirmLabel="Archive" pendingLabel="Archiving" isPending={archiveMutation.isPending} onOpenChange={setArchiveDialogOpen} onConfirm={async () => { try { await archiveMutation.mutateAsync({ name: command.name, archived: true }); setArchiveDialogOpen(false); } catch (error) { toast(error instanceof Error ? error.message : "Could not archive command"); } }} />
      <ConfirmActionDialog
        open={removeDialogOpen}
        title="Remove from Harness Asset Manager"
        description={<>Are you sure you want to remove <strong>{command.name}</strong> from Harness Asset Manager? This will restore raw local files for currently enabled harnesses and stop tracking this command.</>}
        confirmLabel="Remove from HarnessAM"
        pendingLabel="Removing..."
        isPending={unmanageMutation.isPending}
        onOpenChange={setRemoveDialogOpen}
        onConfirm={handleUnmanage}
      />

      <ConfirmActionDialog
        open={discardDialogOpen}
        title={copy.detail.discardTitle}
        description={copy.detail.discardDescription}
        confirmLabel={copy.detail.discardConfirm}
        pendingLabel="Discarding..."
        isPending={false}
        confirmTone="danger"
        onOpenChange={setDiscardDialogOpen}
        onConfirm={() => {
          setDiscardDialogOpen(false);
          onClose();
        }}
      />
    </>
  );
}

function HarnessesSection({
  command,
  targets,
  enabledTargetIds,
  commandPending,
  pendingTarget,
  onToggleTarget,
  copy,
}: {
  command: SlashCommandDto;
  targets: SlashTargetDto[];
  enabledTargetIds: ReadonlySet<string>;
  commandPending: boolean;
  pendingTarget: string | null;
  onToggleTarget: (command: SlashCommandDto, target: SlashTargetDto) => void;
  copy: SlashCommandsCopy;
}) {
  return (
    <DetailSection heading={copy.detail.harnesses}>
      <div className="detail-sheet__bindings" aria-label={copy.detail.harnessesFor(command.name)}>
        {targets.map((target) => {
          const enabled = enabledTargetIds.has(target.id);
          const targetPending = commandPending && pendingTarget === target.id;
          return (
            <div
              key={target.id}
              className="detail-sheet__binding-row"
              data-state={enabled ? "enabled" : "disabled"}
              data-pending={targetPending ? "true" : undefined}
            >
              <DetailBindingIdentity
                harness={target.id}
                label={target.label}
                logoKey={logoKeyForHarness(target.id)}
                statusLabel={enabled ? copy.detail.enabled : copy.detail.disabled}
                tone={enabled ? "enabled" : "disabled"}
                visibleStatus={enabled ? copy.detail.enabled : null}
              />
              <div className="detail-sheet__binding-actions">
                <button
                  type="button"
                  className={`action-pill ${enabled ? "action-pill--danger" : "action-pill--accent"}`}
                  disabled={commandPending || !target.enabled || command.archived}
                  onClick={() => onToggleTarget(command, target)}
                  aria-pressed={enabled}
                  aria-label={enabled ? copy.detail.disableTargetFor(target.label, command.name) : copy.detail.enableTargetFor(target.label, command.name)}
                >
                  {targetPending ? (
                    <Loader2 size={12} className="card-action-spinner" aria-hidden="true" />
                  ) : null}
                  {enabled ? copy.detail.disable : copy.detail.enable}
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </DetailSection>
  );
}

function logoKeyForHarness(id: string): string {
  return id === "claude" ? "claude" : id;
}
