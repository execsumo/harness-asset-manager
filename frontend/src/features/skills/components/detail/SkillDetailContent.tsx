import { userStoreWriteError, type UserStoreRead } from "../../../../api/snapshot";
import { useUserSnapshot } from "../../../projects/workspace";
import { UserScopeBadge } from "../../../projects/UserScopeBadge";
import { tagIdentity } from "../../../../components/tags/tag-identity";
import { useEffect, useId, useMemo, useState } from "react";
import { Star } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { setSkillArchived } from "../../api/client";
import { invalidateSkillsQueries } from "../../api/invalidation";

import { DetailHeader } from "../../../../components/detail/DetailHeader";
import { DetailNote } from "../../../../components/detail/DetailNote";
import { DetailSection } from "../../../../components/detail/DetailSection";
import { DetailSourceLinks, type DetailSourceLink } from "../../../../components/detail/DetailSourceLinks";
import { ErrorBanner } from "../../../../components/ErrorBanner";
import { LoadingSpinner } from "../../../../components/LoadingSpinner";
import { useToast } from "../../../../components/Toast";
import { ConfirmActionDialog } from "../../../../components/ConfirmActionDialog";
import { DocumentSection } from "../../../../components/detail/editing/DocumentSection";
import {
  FrontmatterEditor,
  parseFrontmatterFromYaml,
  serializeFrontmatterToYaml,
  type KnownFieldConfig,
  type OtherFrontmatterEntry,
} from "../../../../components/detail/editing/FrontmatterEditor";
import { skillStatusConcept } from "../../../../lib/product-language";
import { useSkillsCopy, type SkillsCopy } from "../../i18n";
import { useSetSkillTagsMutation, useUpdateSkillDocumentMutation } from "../../api/queries";
import type { StructuralSkillAction } from "../../model/pending";
import type { HarnessCell, SkillDetail, SkillSourceLinks } from "../../model/types";
import { SkillDetailHarnessMatrix } from "./SkillDetailHarnessMatrix";
import { SkillDetailRemoveAction } from "./SkillDetailRemoveAction";
import { SkillDetailTags } from "./SkillDetailTags";
import { SkillDetailUpdateControl } from "./SkillDetailUpdateControl";
import { SkillDetailShell } from "./SkillDetailShell";
import { SkillConformanceNotes } from "./SkillConformanceNotes";
import { SkillPackageContents } from "./SkillPackageContents";

interface SkillDetailContentProps {
  detail: SkillDetail & UserStoreRead;
  knownTags?: string[];
  actionErrorMessage: string;
  queryErrorMessage: string;
  pendingToggleHarnesses: ReadonlySet<string>;
  pendingStructuralAction: StructuralSkillAction | null;
  onClose: () => void;
  onDismissActionError: () => void;
  onManage: () => void;
  onToggleHarness: (cell: HarnessCell) => void;
  onUpdate: () => void;
  onRequestRemove: () => void;
  onRequestDelete: () => void;
}

export function SkillDetailContent({
  detail,
  knownTags,
  actionErrorMessage,
  queryErrorMessage,
  pendingToggleHarnesses,
  pendingStructuralAction,
  onClose,
  onDismissActionError,
  onManage,
  onToggleHarness,
  onUpdate,
  onRequestRemove,
  onRequestDelete,
}: SkillDetailContentProps) {
  const headingId = useId();
  const snapshot = useUserSnapshot();
  const copy = useSkillsCopy();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [archiveDialogOpen, setArchiveDialogOpen] = useState(false);
  const [archivePending, setArchivePending] = useState(false);
  const changeArchive = async (archived: boolean) => {
    setArchivePending(true);
    try {
      await setSkillArchived(detail.skillRef, archived);
      await invalidateSkillsQueries(queryClient);
      toast(archived ? "Skill archived." : "Skill unarchived.");
      setArchiveDialogOpen(false);
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Unable to update archive status.");
    } finally {
      setArchivePending(false);
    }
  };
  const updateDocumentMutation = useUpdateSkillDocumentMutation();
  const setTagsMutation = useSetSkillTagsMutation();

  const isManaged = skillStatusConcept(detail.displayStatus) === "inUse";
  const isStarred = (detail.tags || []).some((t) => tagIdentity(t) === "starred");

  const handleToggleStar = async () => {
    const nextTags = isStarred
      ? (detail.tags || []).filter((t) => tagIdentity(t) !== "starred")
      : ["starred", ...(detail.tags || []).filter((t) => tagIdentity(t) !== "starred")];
    try {
      await setTagsMutation.mutateAsync({
        skillRef: detail.skillRef,
        tags: nextTags,
      });
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Failed to toggle star.");
    }
  };

  const handleAddTag = async (newTag: string) => {
    const nextTags = [...(detail.tags || []), newTag];
    await setTagsMutation.mutateAsync({
      skillRef: detail.skillRef,
      tags: nextTags,
    });
  };

  const handleRemoveTag = async (tagToRemove: string) => {
    const nextTags = (detail.tags || []).filter(
      (t) => t.toLowerCase() !== tagToRemove.toLowerCase(),
    );
    await setTagsMutation.mutateAsync({
      skillRef: detail.skillRef,
      tags: nextTags,
    });
  };

  const hasPendingHarnessToggles = pendingToggleHarnesses.size > 0;
  const structuralLocked = pendingStructuralAction !== null;
  const controlsDisabled = structuralLocked || hasPendingHarnessToggles;

  const errorMessage = actionErrorMessage || queryErrorMessage;
  const dismissError = actionErrorMessage ? onDismissActionError : undefined;

  const showUpdateControl =
    detail.actions.updateStatus !== null &&
    detail.actions.updateStatus !== "local_changes_detected";
  const showFooter = computeShowFooter(detail) || isManaged;
  const showHarnessSection = detail.harnessCells.length > 0;

  // Document & Frontmatter editing state
  const [reviewed, setReviewed] = useState<typeof detail | null>(detail);
  const editBaseline = reviewed ?? detail;

  const initialOtherEntries = useMemo<OtherFrontmatterEntry[]>(() => {
    return (editBaseline.metadata || [])
      .filter((m) => m.key !== "name" && m.key !== "description")
      .map((m, idx) => ({
        id: `entry-${idx}-${m.key}`,
        key: m.key,
        value: m.value,
      }));
  }, [editBaseline.metadata]);

  const [frontmatterMode, setFrontmatterMode] = useState<"structured" | "raw">("structured");
  const [name, setName] = useState(detail.name);
  const [description, setDescription] = useState(detail.description);
  const [otherEntries, setOtherEntries] = useState<OtherFrontmatterEntry[]>(initialOtherEntries);
  const [rawYaml, setRawYaml] = useState("");
  const [initialRawYaml, setInitialRawYaml] = useState("");
  const [bodyValue, setBodyValue] = useState(detail.documentMarkdown ?? "");
  const [saveError, setSaveError] = useState<string | null>(null);
  const [isDiscardDialogOpen, setDiscardDialogOpen] = useState(false);

  const knownFields: KnownFieldConfig[] = useMemo(
    () => [
      {
        key: "name",
        label: "Name",
        value: name,
        onChange: setName,
      },
      {
        key: "description",
        label: "Description",
        value: description,
        onChange: setDescription,
      },
    ],
    [name, description],
  );

  // Compute dirty status
  const isDirty = useMemo(() => {
    if (frontmatterMode === "raw" && rawYaml !== initialRawYaml) return true;
    if (name !== editBaseline.name) return true;
    if (description !== editBaseline.description) return true;
    if (bodyValue !== (editBaseline.documentMarkdown ?? "")) return true;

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
  }, [frontmatterMode, rawYaml, initialRawYaml, name, description, bodyValue, otherEntries, editBaseline, initialOtherEntries]);

  useEffect(() => {
    if (reviewed === detail) return;
    const sameAsset = reviewed?.skillRef === detail.skillRef;
    // A refetch can update the view while a draft still belongs to its original User store.
    if (snapshot && sameAsset && (isDirty || frontmatterMode === "raw")) return;
    setReviewed(detail);
    if (sameAsset && isDirty) return;
    setName(detail.name);
    setDescription(detail.description);
    setOtherEntries(
      (detail.metadata || [])
        .filter((m) => m.key !== "name" && m.key !== "description")
        .map((m, idx) => ({
          id: `entry-${idx}-${m.key}`,
          key: m.key,
          value: m.value,
        })),
    );
    setBodyValue(detail.documentMarkdown ?? "");
    setSaveError(null);
  }, [detail, reviewed, isDirty, frontmatterMode, snapshot]);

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

    let finalName = name;
    let finalDesc = description;
    let finalOther = otherEntries;

    if (frontmatterMode === "raw") {
      const parsed = parseFrontmatterFromYaml(rawYaml, ["name", "description"]);
      if (parsed.error) {
        setSaveError(parsed.error);
        return;
      }
      finalName = parsed.known.name ?? name;
      finalDesc = parsed.known.description ?? description;
      finalOther = parsed.other;
      setName(finalName);
      setDescription(finalDesc);
      setOtherEntries(finalOther);
    }

    const metadataPayload = [
      { key: "name", value: finalName },
      { key: "description", value: finalDesc },
      ...finalOther
        .filter((e) => e.key.trim().length > 0)
        .map((e) => ({ key: e.key.trim(), value: e.value })),
    ];

    try {
      await updateDocumentMutation.mutateAsync({
        skillRef: detail.skillRef,
        userStoreRevision: editBaseline.userStoreRevision,
        body: {
          body: bodyValue,
          metadata: metadataPayload,
        },
      });
      toast(copy.detail.savedSuccess);
      setFrontmatterMode("structured");
      if (snapshot) setReviewed(null);
    } catch (err) {
      setSaveError(userStoreWriteError(err, "Failed to save skill document."));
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
      <SkillDetailShell
        chrome={(
          <div className="skill-detail__chrome">
            <DetailHeader
              utility={<UserScopeBadge destination />}
              title={<h2 id={headingId}>{detail.name}</h2>}
              titleAction={(
                <button
                  type="button"
                  className={`skill-star-btn ${isStarred ? "skill-star-btn--active" : ""}`}
                  aria-label={isStarred ? `Unstar ${detail.name}` : `Star ${detail.name}`}
                  onClick={handleToggleStar}
                >
                  <Star
                    size={18}
                    className={`skill-star-icon ${isStarred ? "skill-star-icon--filled" : ""}`}
                  />
                </button>
              )}
              meta={detail.sourceLinks ? (
                <div className="detail-sheet__meta">
                  <DetailSourceLinks
                    ariaLabel={copy.detail.sourceLinksAria(detail.sourceLinks.repoLabel)}
                    links={skillSourceLinks(detail.sourceLinks, copy)}
                  />
                </div>
              ) : undefined}
              closeLabel={copy.detail.close}
              onClose={handleRequestClose}
            />
            {errorMessage ? (
              <ErrorBanner message={errorMessage} onDismiss={dismissError} />
            ) : null}
            {saveError ? (
              <ErrorBanner message={saveError} onDismiss={() => setSaveError(null)} />
            ) : null}
          </div>
        )}
        body={(
          <>

            {detail.attentionMessage ? (
              <DetailNote>{detail.attentionMessage}</DetailNote>
            ) : null}

            {detail.packageFiles.length > 0 ? (
              <DetailSection heading={copy.detail.packageContents}>
                <SkillPackageContents files={detail.packageFiles} />
              </DetailSection>
            ) : null}

            <DetailSection heading="Tags">
              <SkillDetailTags
                tags={detail.tags || []}
                knownTags={knownTags}
                canEdit={isManaged}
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
                  note={copy.detail.skillPackageNote}
                  validationError={null}
                  disabled={updateDocumentMutation.isPending}
                />
              )}
              bodyValue={bodyValue}
              onBodyChange={setBodyValue}
              bodyLabel="Body (SKILL.md)"
              bodyPlaceholder="Markdown body..."
              isDirty={isDirty}
              isSaving={updateDocumentMutation.isPending}
              onSave={handleSaveDocument}
              onCancel={handleCancelEdit}
              saveLabel={copy.detail.save}
              cancelLabel={copy.detail.cancel}
              unsavedLabel={copy.detail.unsavedChanges}
            />

            {detail.linkedTargets?.some((target) => target.startsWith("hermes:")) ? (
              <DetailNote>
                Editing this skill through a Hermes Bot edits the canonical HAM package, so every
                other Bot bound to it sees the change.
              </DetailNote>
            ) : null}

            {showHarnessSection && !detail.archived ? (
              <DetailSection heading={copy.detail.harnesses}>
                <SkillDetailHarnessMatrix
                  skillName={detail.name}
                  cells={detail.harnessCells}
                  linkedTargets={detail.linkedTargets}
                  locations={detail.locations}
                  pendingToggleHarnesses={pendingToggleHarnesses}
                  pendingStructuralAction={pendingStructuralAction}
                  onToggleCell={onToggleHarness}
                />
              </DetailSection>
            ) : null}

            {detail.conformance.length > 0 ? (
              <DetailSection heading={copy.detail.conformance}>
                <SkillConformanceNotes issues={detail.conformance} />
              </DetailSection>
            ) : null}

          </>
        )}
        footer={showFooter ? (
          <>
            {isManaged ? (
              <button type="button" className="action-pill action-pill--md" disabled={archivePending || controlsDisabled}
                onClick={() => detail.archived ? void changeArchive(false) : setArchiveDialogOpen(true)}>
                {detail.archived ? "Unarchive" : "Archive"}
              </button>
            ) : null}
            {detail.actions.canManage ? (
              <button
                type="button"
                className="action-pill action-pill--md action-pill--accent"
                disabled={controlsDisabled}
                onClick={onManage}
              >
                {pendingStructuralAction === "manage" ? (
                  <LoadingSpinner size="sm" label={copy.detail.managingSkill} />
                ) : null}
                {copy.detail.addToSkillManager}
              </button>
            ) : null}
            {showUpdateControl ? (
              <SkillDetailUpdateControl
                updateStatus={detail.actions.updateStatus!}
                pending={pendingStructuralAction === "update"}
                disabled={controlsDisabled}
                onUpdate={onUpdate}
              />
            ) : null}
            {detail.actions.stopManagingStatus !== null ? (
              <SkillDetailRemoveAction
                status={detail.actions.stopManagingStatus}
                disabled={controlsDisabled}
                onRequestRemove={onRequestRemove}
              />
            ) : null}
            {detail.actions.canDelete ? (
              <button
                type="button"
                className="action-pill action-pill--md action-pill--danger"
                disabled={controlsDisabled}
                onClick={onRequestDelete}
              >
                {pendingStructuralAction === "delete" ? (
                  <LoadingSpinner size="sm" label={copy.confirm.deletingSkill} />
                ) : null}
                {copy.detail.deleteSkill}
              </button>
            ) : null}
          </>
        ) : undefined}
        bodyAriaLabelledBy={headingId}
      />

      <ConfirmActionDialog
        open={archiveDialogOpen}
        title="Archive skill?"
        description="This removes the skill from all harnesses. Its files and tags remain in the library."
        confirmLabel="Archive"
        pendingLabel="Archiving..."
        isPending={archivePending}
        onOpenChange={setArchiveDialogOpen}
        onConfirm={() => changeArchive(true)}
      />
      <ConfirmActionDialog
        open={isDiscardDialogOpen}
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

function skillSourceLinks(sourceLinks: SkillSourceLinks, copy: SkillsCopy): DetailSourceLink[] {
  const links: DetailSourceLink[] = [
    {
      href: sourceLinks.repoUrl,
      label: sourceLinks.repoLabel,
      kind: "repo",
    },
  ];
  if (sourceLinks.folderUrl) {
    links.push({
      href: sourceLinks.folderUrl,
      label: copy.detail.openSkillFolder,
      kind: "folder",
    });
  }
  return links;
}

function computeShowFooter(detail: SkillDetail): boolean {
  return (
    detail.actions.canManage ||
    (detail.actions.updateStatus !== null && detail.actions.updateStatus !== "local_changes_detected") ||
    detail.actions.stopManagingStatus !== null ||
    detail.actions.canDelete
  );
}
