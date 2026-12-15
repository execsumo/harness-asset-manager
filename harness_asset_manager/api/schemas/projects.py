from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    with_config,
)
from typing_extensions import NotRequired, TypedDict

from harness_asset_manager.application.projects.registry import RootStatus
from harness_asset_manager.harness.catalog import (
    PreferenceKey,
    ProjectFamily,
    ProjectHarness,
    ProjectObservedFamily,
)

ProjectName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9](?:[a-z0-9_-]{0,126}[a-z0-9])?$")]
Digest = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]


class ProjectModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectCreate(ProjectModel):
    root: Annotated[str, StringConstraints(min_length=1, max_length=4096)]
    name: ProjectName
    enabledHarnesses: tuple[ProjectHarness, ...] = ()


class ProjectUpdate(ProjectModel):
    name: ProjectName | None = None
    enabledHarnesses: tuple[ProjectHarness, ...] | None = None


class ProjectRelink(ProjectModel):
    root: Annotated[str, StringConstraints(min_length=1, max_length=4096)]
    deviceChangeReview: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None


class ProjectRecord(ProjectModel):
    id: UUID
    root: str
    name: str
    enabledHarnesses: tuple[ProjectHarness, ...]
    rootStatus: RootStatus
    deviceChangeReview: str | None = None
    locationRevision: int = Field(default=0, ge=0)


class ProjectWriteCapability(ProjectModel):
    configured: bool
    available: bool
    reason: Literal["available", "disabled", "restart_required", "unavailable"]


class ProjectWriteSettings(ProjectModel):
    transfers: ProjectWriteCapability
    userImports: ProjectWriteCapability
    preferenceCopies: ProjectWriteCapability


class ProjectUserImportsSetting(ProjectModel):
    enabled: StrictBool


class ProjectAssetChangesSetting(ProjectModel):
    enabled: StrictBool


class ProjectRecoveryTransaction(ProjectModel):
    transactionId: UUID
    purpose: Literal["asset_transfer", "copy_preferences", "project_asset_edit", "unknown"]
    status: Literal["confirmable", "manual"]
    relativePaths: list[str]
    retainedPath: str
    guidance: str


class ProjectRecovery(ProjectModel):
    transactions: list[ProjectRecoveryTransaction]
    guidance: str | None = None


class ProjectTarget(ProjectModel):
    harness: ProjectHarness
    family: ProjectFamily
    pathTemplate: str
    preferenceKeys: tuple[PreferenceKey, ...]
    verification: Literal["pending"] = Field(
        default="pending", description="Native harness loading evidence, independent of HAM write availability.",
    )


class ProjectObservedTarget(ProjectModel):
    harness: ProjectHarness
    family: ProjectObservedFamily
    pathTemplate: str
    verification: Literal["pending"] = "pending"


class ProjectRegistryResponse(ProjectModel):
    projects: list[ProjectRecord]
    targets: list[ProjectTarget]
    observedTargets: list[ProjectObservedTarget] = Field(default_factory=list)
    transferWritesAvailable: StrictBool = Field(default_factory=bool)
    userImportWritesAvailable: StrictBool = Field(
        default_factory=bool, description="Create-only canonical User imports are enabled.",
    )
    preferenceCopyWritesAvailable: StrictBool = Field(
        default_factory=bool, description="The local allowlisted Claude preference copy routes are enabled.",
    )


class UserScope(ProjectModel):
    kind: Literal["user"]


class ProjectScope(ProjectModel):
    kind: Literal["project"]
    projectId: UUID


Scope = Annotated[UserScope | ProjectScope, Field(discriminator="kind")]


class AssetLocator(ProjectModel):
    scope: Scope
    harness: ProjectHarness
    family: Literal["skills", "agents", "slash_commands"]
    slug: Slug


class PreferenceLocator(ProjectModel):
    scope: Scope
    harness: Literal["claude"]
    family: Literal["configs"]
    keys: Annotated[
        tuple[PreferenceKey, ...], Field(min_length=1, max_length=2, json_schema_extra={"uniqueItems": True}),
    ]

    @field_validator("keys")
    @classmethod
    def distinct_keys(cls, keys: tuple[PreferenceKey, ...]) -> tuple[PreferenceKey, ...]:
        if len(set(keys)) != len(keys):
            raise ValueError("Preference keys must be distinct.")
        return keys


@with_config(ConfigDict(extra="forbid"))
class PreferenceValues(TypedDict, total=False):
    showTurnDuration: StrictBool
    spinnerTipsEnabled: StrictBool


class PreferenceChange(ProjectModel):
    key: PreferenceKey
    before: StrictBool | None
    after: StrictBool


class RevisionPin(ProjectModel):
    sourceId: UUID
    revision: Digest
    installedDigest: Digest


class ProjectAsset(ProjectModel):
    locator: AssetLocator
    relativePath: str
    pin: RevisionPin | None
    localStatus: Literal["unmanaged", "pinned", "modified", "missing", "invalid", "collision"]
    sourceStatus: Literal["unmapped", "unavailable", "current", "update_available"]
    sourceMapped: StrictBool | None = None
    availableRevision: Digest | None = None
    reason: str | None = None
    resyncAvailable: StrictBool = Field(default_factory=bool)
    description: str | None = None


class ProjectInventoryIssue(ProjectModel):
    relativePath: str
    reason: str


class ProjectAssetsInventory(ProjectModel):
    scope: ProjectScope
    harness: ProjectHarness
    family: Literal["skills", "agents", "slash_commands"]
    items: list[ProjectAsset]
    recoveryRequired: bool
    issues: list[ProjectInventoryIssue] = Field(default_factory=list)


@with_config(ConfigDict(extra="forbid"))
class ProjectObservedAsset(TypedDict):
    id: str
    name: str
    relativePath: str
    description: NotRequired[str]


class ProjectObservedInventory(ProjectModel):
    scope: ProjectScope
    harness: ProjectHarness
    family: ProjectObservedFamily
    items: list[ProjectObservedAsset]
    recoveryRequired: bool
    issues: list[ProjectInventoryIssue]


class ProjectPreferencesInventory(ProjectModel):
    scope: ProjectScope
    harness: Literal["claude"]
    family: Literal["configs"]
    values: PreferenceValues
    recoveryRequired: bool


class AssetPreviewRequest(ProjectModel):
    operation: Literal["install", "update", "resync", "import_to_user"]
    source: AssetLocator | None = None
    destination: AssetLocator
    revision: Digest | None = None
    linkExisting: StrictBool = False
    selectionToken: UUID | None = Field(
        default=None, description="Selection from explicit capture or check-updates. Required for install and update.",
    )


class ProjectTransferPreviewRequest(AssetPreviewRequest):
    operation: Literal["install", "update", "resync"]


class UserImportPreviewRequest(ProjectModel):
    operation: Literal["import_to_user"]
    source: AssetLocator
    destination: AssetLocator
    revision: Digest | None = None


class PreferencePreviewRequest(ProjectModel):
    operation: Literal["copy_preferences"]
    source: PreferenceLocator
    destination: PreferenceLocator


class PreviewMetadata(ProjectModel):
    token: str
    expiresAt: str
    destinationPath: str


class ProjectFileVersion(ProjectModel):
    digest: Digest
    size: int
    executable: bool


class ProjectFileChange(ProjectModel):
    path: str
    before: ProjectFileVersion | None
    after: ProjectFileVersion | None


class AssetCollision(ProjectModel):
    code: Literal["collision"] = "collision"
    error: str
    destination: AssetLocator
    destinationPath: str
    diff: str
    fileChanges: list[ProjectFileChange]


class AssetPreview(PreviewMetadata):
    operation: Literal["install", "update", "resync", "import_to_user"]
    destination: AssetLocator
    effect: Literal["create", "replace", "link", "no_change"]
    diff: str
    pin: RevisionPin
    rendererVersion: str
    fileChanges: list[ProjectFileChange] = Field(default_factory=list)
    localChanges: list[ProjectFileChange] | None = None


class PreferencePreview(PreviewMetadata):
    operation: Literal["copy_preferences"]
    destination: PreferenceLocator
    effect: Literal["create", "patch", "no_change"]
    changes: list[PreferenceChange]


class ApplyRequest(ProjectModel):
    token: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    confirmReplacement: StrictBool = Field(
        default_factory=bool,
        description="Explicit confirmation of the reviewed replacement. Required when effect is replace.",
    )


class ConfirmedProjectEffect(ProjectModel):
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirmation(cls, value: object) -> object:
        if value is not True:
            raise ValueError("Explicit confirmation is required.")
        return value


class UserImportApplyRequest(ConfirmedProjectEffect):
    token: UUID
    source: AssetLocator
    destination: AssetLocator


class PreferenceApplyRequest(ConfirmedProjectEffect):
    token: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    source: PreferenceLocator
    destination: PreferenceLocator


class AffectedTarget(ProjectModel):
    locator: AssetLocator | PreferenceLocator
    resultingDigest: Digest | None


class ApplyResult(ProjectModel):
    affected: list[AffectedTarget]


class CheckUpdatesRequest(ProjectModel):
    target: AssetLocator


class CheckUpdatesResult(ProjectModel):
    target: AssetLocator
    sourceStatus: Literal["unmapped", "unavailable", "current", "update_available"]
    availableRevision: Digest | None
    localStatus: Literal["pinned", "modified", "missing"] | None = None
    selectionToken: UUID | None = None


class CaptureRevisionRequest(ProjectModel):
    source: AssetLocator
    saveAsOrigin: StrictBool = False


class CaptureRevisionResult(ProjectModel):
    sourceId: UUID
    revision: Digest
    selectionToken: UUID


class ReconnectSourceRequest(ProjectModel):
    target: AssetLocator
    source: AssetLocator
    verifiedRevision: Digest
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirmation(cls, value: object) -> object:
        if value is not True:
            raise ValueError("Explicit confirmation is required.")
        return value


class ReconnectSourceResult(ProjectModel):
    target: AssetLocator
    pin: RevisionPin


# Published as components for typed mocks and downstream development.
# Runtime route registration is separate.
FUTURE_PROJECT_MODELS = (
    AssetPreviewRequest, PreferencePreviewRequest, AssetPreview, PreferencePreview,
    ApplyRequest, ApplyResult, CheckUpdatesRequest, CheckUpdatesResult,
    ReconnectSourceRequest, ReconnectSourceResult,
)
