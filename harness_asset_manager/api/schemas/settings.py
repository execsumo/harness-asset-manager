from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class SettingsStorageResponse(BaseModel):
    platform: Literal["macos", "linux"]
    configDir: str
    dataDir: str
    stateDir: str
    storeDir: str
    defaultStoreDir: str
    storeConfigPath: str
    storeSource: Literal["default", "config", "env", "xdg", "state_dir"]
    isCustomStore: bool
    needsStoreSetup: bool
    canChangeStore: bool
    changeStoreDisabledReason: str | None = None
    skillsStorePath: str
    marketplaceCachePath: str
    settingsPath: str


class SettingsHarnessResponse(BaseModel):
    harness: str
    label: str
    logoKey: str | None = None
    supportEnabled: bool
    installed: bool
    managedLocation: str | None


class SettingsAutoAdoptResponse(BaseModel):
    """Whether Harness Asset Manager may repair drifted bindings without being asked."""

    agents: bool
    skills: bool
    slash_commands: bool
    mcp: bool
    hooks: bool
    permissions: bool


class SettingsDisplayResponse(BaseModel):
    showSkillAgentTags: bool = True


class SettingsResponse(BaseModel):
    storage: SettingsStorageResponse
    harnesses: list[SettingsHarnessResponse]
    autoAdopt: SettingsAutoAdoptResponse
    autoAdoptHarnesses: dict[str, list[str]]
    autoAdoptHarnessOptions: dict[str, list[str]]
    display: SettingsDisplayResponse = SettingsDisplayResponse()


class SetAutoAdoptRequest(BaseModel):
    enabled: bool


class SetAutoAdoptHarnessesRequest(BaseModel):
    harnesses: list[str]


class SetDisplayPreferenceRequest(BaseModel):
    value: bool


class RelocateStoreRequest(BaseModel):
    mode: Literal["move", "use"]
    path: str
    create: bool = False


class FailedSymlinkDto(BaseModel):
    linkPath: str
    error: str


class RelocateStoreResponse(BaseModel):
    ok: bool
    mode: Literal["move", "use"]
    previousStoreDir: str
    storeDir: str
    repointedLinks: int
    failedLinks: list[FailedSymlinkDto]
    warnings: list[str]
    bootstrapLinkableCount: int
    storage: SettingsStorageResponse


__all__ = [
    "FailedSymlinkDto",
    "RelocateStoreRequest",
    "RelocateStoreResponse",
    "SetAutoAdoptRequest",
    "SetAutoAdoptHarnessesRequest",
    "SetDisplayPreferenceRequest",
    "SettingsDisplayResponse",
    "SettingsAutoAdoptResponse",
    "SettingsHarnessResponse",
    "SettingsResponse",
    "SettingsStorageResponse",
]
