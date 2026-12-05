from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .agents import AutoEnabledSkillResponse, AutoEnableFailureResponse
from .common import HarnessTarget


class EnableSkillRequest(HarnessTarget):
    pass


class DisableSkillRequest(HarnessTarget):
    pass


class SetSkillHarnessesRequest(BaseModel):
    target: Literal["enabled", "disabled"] = Field(
        ...,
        description="Target state to apply to every interactive harness cell on this skill",
    )


class InstallMarketplaceSkillRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    install_token: str = Field(..., alias="installToken", min_length=1)


SkillStatus = Literal["Managed", "Unmanaged"]
HarnessCellState = Literal["enabled", "disabled", "found", "empty"]
SkillUpdateStatus = Literal[
    "update_available",
    "no_update_available",
    "no_source_available",
    "local_changes_detected",
]
SkillStopManagingStatus = Literal["available", "disabled_no_enabled"]


class SetSkillHarnessesFailureResponse(BaseModel):
    harness: str
    error: str


class SetSkillHarnessesResultResponse(BaseModel):
    ok: bool
    succeeded: list[str]
    failed: list[SetSkillHarnessesFailureResponse]


class BulkManageFailureResponse(BaseModel):
    skillRef: str
    name: str
    error: str


class BulkManageResultResponse(BaseModel):
    ok: bool
    managedCount: int
    skippedCount: int
    failures: list[BulkManageFailureResponse]


class SkillsSummaryResponse(BaseModel):
    managed: int
    unmanaged: int


class HarnessColumnResponse(BaseModel):
    harness: str
    label: str
    logoKey: str | None = None
    installed: bool


class SkillRowActionsResponse(BaseModel):
    canManage: bool
    canStopManaging: bool
    canDelete: bool


class HarnessCellResponse(BaseModel):
    harness: str
    label: str
    logoKey: str | None = None
    state: HarnessCellState
    interactive: bool


class AgentAttachmentResponse(BaseModel):
    ref: str
    name: str
    role: str | None = None


class SkillTableRowResponse(BaseModel):
    archived: bool = False
    skillRef: str
    name: str
    slug: str | None = None
    description: str
    displayStatus: SkillStatus
    tags: list[str] = Field(default_factory=list)
    agents: list[AgentAttachmentResponse] = Field(default_factory=list)
    actions: SkillRowActionsResponse
    cells: list[HarnessCellResponse]
    conformance: list[SkillConformanceIssueResponse] = Field(default_factory=list)


class SkillsPageResponse(BaseModel):
    summary: SkillsSummaryResponse
    harnessColumns: list[HarnessColumnResponse]
    rows: list[SkillTableRowResponse]
    agentOptions: list[AgentAttachmentResponse] = []


class SkillDetailActionsResponse(BaseModel):
    canManage: bool
    stopManagingStatus: SkillStopManagingStatus | None
    stopManagingHarnessLabels: list[str]
    canDelete: bool
    deleteHarnessLabels: list[str]


class SkillLocationResponse(BaseModel):
    kind: Literal["shared", "harness"]
    harness: str | None
    label: str
    scope: str | None
    path: str | None
    revision: str | None
    sourceKind: str
    sourceLocator: str
    detail: str | None


class SkillSourceLinksResponse(BaseModel):
    repoLabel: str
    repoUrl: str
    folderUrl: str | None


class SkillConformanceIssueResponse(BaseModel):
    """One departure from the Agent Skills specification, phrased as a correction."""

    code: str
    message: str


class SkillMetadataEntryResponse(BaseModel):
    key: str
    value: str


class UpdateSkillDocumentRequest(BaseModel):
    body: str
    metadata: list[SkillMetadataEntryResponse] | dict[str, str] | None = None


class CreateSkillRequest(BaseModel):
    """A skill authored in Harness Asset Manager rather than adopted from disk."""

    name: str
    description: str = ""
    body: str = ""
    metadata: list[SkillMetadataEntryResponse] = Field(default_factory=list)
    harnesses: list[str] = Field(default_factory=list)


class CreateSkillFailureResponse(BaseModel):
    harness: str
    error: str


class CreateSkillResponse(BaseModel):
    """The created skill, plus every harness it could not be bound to.

    ``ok`` is false when a binding failed; the package still exists, which is why the
    client reports the failures instead of treating the whole create as lost.
    """

    ok: bool
    skillRef: str
    name: str
    packageDir: str
    boundHarnesses: list[str] = Field(default_factory=list)
    harnessFailures: list[CreateSkillFailureResponse] = Field(default_factory=list)


class SetSkillTagsRequest(BaseModel):
    tags: list[str] = Field(default_factory=list)


class SkillTagsResponse(BaseModel):
    tags: list[str] = Field(default_factory=list)


class SkillDetailResponse(BaseModel):
    archived: bool = False
    skillRef: str
    name: str
    description: str
    displayStatus: SkillStatus
    attentionMessage: str | None
    tags: list[str] = Field(default_factory=list)
    agents: list[AgentAttachmentResponse] = Field(default_factory=list)
    actions: SkillDetailActionsResponse
    harnessCells: list[HarnessCellResponse]
    locations: list[SkillLocationResponse]
    sourceLinks: SkillSourceLinksResponse | None
    documentMarkdown: str | None
    metadata: list[SkillMetadataEntryResponse] = Field(default_factory=list)
    packageFiles: list[str] = Field(default_factory=list)
    conformance: list[SkillConformanceIssueResponse] = Field(default_factory=list)


class SkillSourceStatusResponse(BaseModel):
    updateStatus: SkillUpdateStatus | None


class SkippedAgentResponse(BaseModel):
    ref: str
    reason: str


class AttachAgentsRequest(BaseModel):
    skillRefs: list[str]
    agentRefs: list[str]
    mode: Literal["attach", "detach"]
    dryRun: bool = False


class AttachAgentsResponse(BaseModel):
    changed: list[str]
    skipped: list[SkippedAgentResponse]
    autoEnabled: list[AutoEnabledSkillResponse]
    failed: list[AutoEnableFailureResponse]


__all__ = [
    "AgentAttachmentResponse",
    "AttachAgentsRequest",
    "AttachAgentsResponse",
    "BulkManageFailureResponse",
    "BulkManageResultResponse",
    "CreateSkillFailureResponse",
    "CreateSkillRequest",
    "CreateSkillResponse",
    "DisableSkillRequest",
    "EnableSkillRequest",
    "HarnessCellResponse",
    "HarnessCellState",
    "HarnessColumnResponse",
    "InstallMarketplaceSkillRequest",
    "SetSkillHarnessesFailureResponse",
    "SetSkillHarnessesRequest",
    "SetSkillHarnessesResultResponse",
    "SetSkillTagsRequest",
    "SkillConformanceIssueResponse",
    "SkillDetailActionsResponse",
    "SkillDetailResponse",
    "SkillLocationResponse",
    "SkillMetadataEntryResponse",
    "SkillRowActionsResponse",
    "SkillSourceLinksResponse",
    "SkillSourceStatusResponse",
    "SkillStatus",
    "SkillStopManagingStatus",
    "SkillTableRowResponse",
    "SkillTagsResponse",
    "SkillUpdateStatus",
    "SkillsPageResponse",
    "SkillsSummaryResponse",
    "UpdateSkillDocumentRequest",
]
