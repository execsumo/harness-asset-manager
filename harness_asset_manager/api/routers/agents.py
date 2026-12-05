from __future__ import annotations

from typing import Union

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from harness_asset_manager.api.deps import (
    GuardedUserWrite,
    get_container,
    get_user_read_container,
)
from harness_asset_manager.api.schemas.agents import (
    AdoptAgentConflictResponse,
    AdoptAgentRequest,
    AdoptAgentResponse,
    AdoptAgentValidationResponse,
    AdoptAllAgentsResponse,
    AdoptAllSkippedResponse,
    AgentActionsResponse,
    AgentBindingResponse,
    AgentColumnResponse,
    AgentConfigEntryResponse,
    AgentDetailResponse,
    AgentEntryResponse,
    AgentHarnessDetailResponse,
    AgentHarnessRequest,
    AgentInventoryResponse,
    AgentIssueResponse,
    AgentMcpBindingResponse,
    AgentMutationFailureResponse,
    AgentRepairResponse,
    AgentSkillResponse,
    AgentTagsResponse,
    AutoEnabledSkillResponse,
    AutoEnableFailureResponse,
    CreateAgentRequest,
    HermesOptionsResponse,
    HermesProviderOptionResponse,
    SetAgentHarnessesRequest,
    SetAgentHarnessesResultResponse,
    SetAgentTagsRequest,
    UpdateAgentRequest,
)
from harness_asset_manager.api.schemas.common import ErrorResponse, OkResponse
from harness_asset_manager.application import BackendContainer
from harness_asset_manager.application.agents import (
    MODE_DEFAULT,
    SPAWNING_DEFAULT,
    TRUST_PROJECT_DEFAULT,
    AgentAdoptConflict,
    AgentAdoptionValidationError,
    AgentDetail,
    validate_background,
    validate_bool_setting,
    validate_color,
    validate_effort,
    validate_isolation,
    validate_max_turns,
    validate_memory,
    validate_mode,
)
from harness_asset_manager.application.agents.hermes_profile import (
    ensure_profile,
    hermes_provider_options,
)
from harness_asset_manager.application.agents.parser import split_frontmatter
from harness_asset_manager.errors import MutationError

router = APIRouter(prefix="/api/agents", tags=["Agents"])


@router.get("/hermes-options", response_model=HermesOptionsResponse)
def hermes_options(
    container: BackendContainer = Depends(get_user_read_container),
) -> HermesOptionsResponse:
    return HermesOptionsResponse(
        providers=[HermesProviderOptionResponse(**option) for option in hermes_provider_options(container.hermes_root)]
    )


@router.get("", response_model=AgentInventoryResponse)
def list_agents(
    include_archived: bool = False, snapshot: bool = False,
    container: BackendContainer = Depends(get_user_read_container),
) -> AgentInventoryResponse:
    inventory = container.agents_inventory.snapshot() if snapshot else container.agents_inventory.build()
    archive = container.agents_inventory.archive
    archived = archive.load() if archive else set()
    return AgentInventoryResponse(
        columns=[
            AgentColumnResponse(
                harness=column.id,
                label=column.label,
                logoKey=column.logo_key,
                installed=column.installed,
            )
            for column in inventory.columns
        ],
        entries=[
            AgentEntryResponse(
                archived=f"agents:{entry.ref}" in archived,
                ref=entry.ref,
                name=entry.name,
                description=entry.description,
                kind=entry.kind,
                harnessPath=str(entry.harness_path) if entry.harness_path else None,
                bindings=[
                    AgentBindingResponse(
                        harness=binding.harness, state=binding.state, detail=binding.detail
                    )
                    for binding in entry.bindings
                ],
                actions=AgentActionsResponse(
                    canAdopt=entry.can_adopt, canDelete=entry.can_delete
                ),
                tags=list(entry.tags),
                skills=[
                    AgentSkillResponse(slug=s.slug, name=s.name) for s in entry.skills
                ],
            )
            for entry in inventory.entries
            if include_archived or f"agents:{entry.ref}" not in archived
        ],
        issues=[
            AgentIssueResponse(name=issue.name, reason=issue.reason) for issue in inventory.issues
        ],
        recentRepairs=[
            AgentRepairResponse(
                at=repair.at,
                ref=repair.ref,
                harness=repair.harness,
                action=repair.action,
                detail=repair.detail,
            )
            for repair in container.agents_audit.recent()
        ],
    )


@router.post("", response_model=AgentDetailResponse)
def create_agent(
    body: CreateAgentRequest,
    container: BackendContainer = Depends(get_container),
) -> AgentDetailResponse:
    validated_skills = container.agents_mutations.validate_skills(body.skills)
    validated_mcp_servers = container.agents_mutations.validate_mcp_servers(body.mcpServers)
    agent = container.agents_store.create(
        name=body.name,
        description=body.description,
        prompt=body.prompt,
        tools=tuple(body.tools),
        skills=validated_skills,
        mcp_servers=tuple(body.mcpServers),
        color=validate_color(body.color),
        model=body.model,
        effort=validate_effort(body.effort),
        max_turns=validate_max_turns(body.maxTurns),
        isolation=validate_isolation(body.isolation),
        disallowed_tools=tuple(body.disallowedTools),
        background=validate_background(body.background),
        role=body.role,
        harness=body.harness,
        memory=validate_memory(body.memory),
        mode=validate_mode(body.mode) or MODE_DEFAULT,
        spawning=validate_bool_setting(body.spawning, label="spawning", code="invalid_spawning") or SPAWNING_DEFAULT,
        trust_project=validate_bool_setting(body.trustProject, label="trust-project", code="invalid_trust_project") or TRUST_PROJECT_DEFAULT,
        hermes_provider=body.hermesProvider,
        hermes_model=body.hermesModel,
    )
    # Binding happens here rather than in a follow-up request from the client: a second
    # call that fails would leave an agent nobody asked for, bound to nothing, with no undo.
    harness_failures: list[AgentMutationFailureResponse] = []
    try:
        ensure_profile(agent, container.hermes_root)
    except Exception as error:  # noqa: BLE001 - profile failure must not roll back the agent
        harness_failures.append(
            AgentMutationFailureResponse(
                harness="hermes",
                error=f"Hermes profile configuration failed: {error}",
            )
        )
    if body.harnesses:
        supported, rejected = container.agents_mutations.partition_harnesses(body.harnesses)
        if supported:
            _succeeded, failed = container.agents_mutations.set_harnesses(agent.slug, supported)
            rejected.extend(failed)
        harness_failures.extend(
            AgentMutationFailureResponse(harness=harness, error=error)
            for harness, error in rejected
        )
    if validated_mcp_servers:
        container.agents_mutations.set_mcp_bindings(agent.slug, validated_mcp_servers)
    container.invalidation.invalidate_all()
    return _require_detail(container, agent.slug, harness_failures=harness_failures)


@router.post("/adopt-all", response_model=AdoptAllAgentsResponse)
def adopt_all_agents(
    container: BackendContainer = Depends(get_container),
) -> AdoptAllAgentsResponse:
    result = container.agents_mutations.adopt_all()
    container.invalidation.invalidate_all()
    return AdoptAllAgentsResponse(
        ok=True,
        adopted=list(result.adopted),
        skipped=[AdoptAllSkippedResponse(ref=ref, reason=reason) for ref, reason in result.skipped],
    )


@router.put("/{agent_ref:path}/tags", response_model=AgentTagsResponse)
def set_agent_tags(
    agent_ref: str,
    body: SetAgentTagsRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    result = container.agents_mutations.set_tags(agent_ref, body.tags)
    container.invalidation.invalidate_all()
    return result


@router.get("/{agent_ref:path}", response_model=AgentDetailResponse)
def get_agent(
    agent_ref: str,
    container: BackendContainer = Depends(get_user_read_container),
) -> AgentDetailResponse:
    detail = container.agents_inventory.detail(agent_ref)
    if detail is None:
        raise MutationError(f"agent not found: {agent_ref}", status=404)
    response = _detail(detail)
    archive = container.agents_inventory.archive
    response.archived = bool(archive and archive.is_archived("agents", agent_ref))
    return response


@router.put("/{agent_ref:path}", response_model=AgentDetailResponse)
def update_agent(
    agent_ref: str,
    body: UpdateAgentRequest,
    container: GuardedUserWrite,
) -> AgentDetailResponse:
    extra_metadata = None
    if body.metadata is not None:
        extra_metadata = [
            (
                entry.key,
                entry.rawValue if entry.rawValue is not None else entry.value,
            )
            for entry in body.metadata
        ]

    validated_skills = (
        container.agents_mutations.validate_skills(body.skills)
        if body.skills is not None
        else None
    )
    validated_mcp_servers = (
        container.agents_mutations.validate_mcp_servers(body.mcpServers)
        if body.mcpServers is not None
        else None
    )
    validated_color = validate_color(body.color)
    validated_effort = validate_effort(body.effort)
    validated_max_turns = validate_max_turns(body.maxTurns)
    validated_isolation = validate_isolation(body.isolation)
    validated_background = validate_background(body.background)
    validated_memory = validate_memory(body.memory)
    validated_mode = validate_mode(body.mode)
    validated_spawning = validate_bool_setting(body.spawning, label="spawning", code="invalid_spawning")
    validated_trust_project = validate_bool_setting(body.trustProject, label="trust-project", code="invalid_trust_project")
    profile_failures: list[AgentMutationFailureResponse] = []

    if "/" in agent_ref:
        # Unmanaged ref (<harness>/<slug>): edit the harness file in place.
        if body.name is None or body.description is None:
            raise MutationError("name and description are required to edit an unmanaged agent")
        unmanaged_detail = container.agents_inventory.detail(agent_ref)
        if unmanaged_detail is None:
            raise MutationError(f"agent not found: {agent_ref}", status=404)
        prev_skills = tuple(s.slug for s in unmanaged_detail.skills)
        container.agents_mutations.update_unmanaged(
            agent_ref,
            name=body.name,
            description=body.description,
            prompt=body.prompt,
            tools=tuple(body.tools) if body.tools is not None else None,
            skills=validated_skills,
            color=validated_color,
            model=body.model,
            effort=validated_effort,
            max_turns=validated_max_turns,
            isolation=validated_isolation,
            disallowed_tools=tuple(body.disallowedTools) if body.disallowedTools is not None else None,
            background=validated_background,
            role=body.role,
            harness=body.harness,
            memory=validated_memory,
            mode=validated_mode,
            spawning=validated_spawning,
            trust_project=validated_trust_project,
            metadata=extra_metadata,
        )
    else:
        current = container.agents_store.get(agent_ref)
        if current is None:
            raise MutationError(f"agent not found: {agent_ref}", status=404)
        previous = current
        prev_skills = current.skills
        container.agents_store.update(
            agent_ref,
            name=body.name,
            description=body.description,
            prompt=body.prompt,
            tools=tuple(body.tools) if body.tools is not None else None,
            skills=validated_skills,
            color=validated_color,
            model=body.model,
            effort=validated_effort,
            max_turns=validated_max_turns,
            isolation=validated_isolation,
            disallowed_tools=tuple(body.disallowedTools) if body.disallowedTools is not None else None,
            background=validated_background,
            role=body.role,
            harness=body.harness,
            memory=validated_memory,
            mode=validated_mode,
            spawning=validated_spawning,
            trust_project=validated_trust_project,
            hermes_provider=body.hermesProvider,
            hermes_model=body.hermesModel,
            metadata=extra_metadata,
        )
        updated = container.agents_store.get(agent_ref)
        if updated is not None:
            try:
                ensure_profile(
                    updated,
                    container.hermes_root,
                    previous=previous,
                )
            except Exception as error:  # noqa: BLE001 - keep the HAM agent update
                profile_failures.append(
                    AgentMutationFailureResponse(
                        harness="hermes",
                        error=f"Hermes profile configuration failed: {error}",
                    )
                )
        if validated_mcp_servers is not None:
            container.agents_mutations.set_mcp_bindings(agent_ref, validated_mcp_servers)

    skills_changed = validated_skills is not None and validated_skills != prev_skills
    auto_enabled_pairs: list[tuple[str, str]] = []
    failed_pairs: list[tuple[str, str, str]] = []
    if skills_changed and validated_skills:
        auto_enabled_pairs, failed_pairs = (
            container.agents_mutations.auto_enable_skills_for_agent(agent_ref, validated_skills)
        )

    container.invalidation.invalidate_all()
    return _require_detail(
        container,
        agent_ref,
        auto_enabled=[
            AutoEnabledSkillResponse(skillRef=ref, harness=h)
            for ref, h in auto_enabled_pairs
        ],
        failed=[
            AutoEnableFailureResponse(skillRef=ref, harness=h, error=err)
            for ref, h, err in failed_pairs
        ],
        harness_failures=profile_failures,
    )


@router.delete("/{agent_ref:path}", response_model=OkResponse)
def delete_agent(
    agent_ref: str,
    container: BackendContainer = Depends(get_container),
) -> OkResponse:
    container.agents_mutations.delete(agent_ref)
    container.invalidation.invalidate_all()
    return OkResponse(ok=True)


@router.post("/{agent_ref:path}/unmanage", response_model=OkResponse)
def unmanage_agent(
    agent_ref: str,
    container: BackendContainer = Depends(get_container),
) -> OkResponse:
    container.agents_mutations.unmanage(agent_ref)
    container.invalidation.invalidate_all()
    return OkResponse(ok=True)


@router.post("/{agent_ref:path}/archive", response_model=OkResponse)
def archive_agent(agent_ref: str, container: BackendContainer = Depends(get_container)) -> OkResponse:
    container.agents_mutations.set_archived(agent_ref, archived=True)
    container.invalidation.invalidate_all()
    return OkResponse(ok=True)


@router.post("/{agent_ref:path}/unarchive", response_model=OkResponse)
def unarchive_agent(agent_ref: str, container: BackendContainer = Depends(get_container)) -> OkResponse:
    container.agents_mutations.set_archived(agent_ref, archived=False)
    container.invalidation.invalidate_all()
    return OkResponse(ok=True)


@router.post("/{agent_ref:path}/enable", response_model=OkResponse)
def enable_agent(
    agent_ref: str,
    body: AgentHarnessRequest,
    container: BackendContainer = Depends(get_container),
) -> OkResponse:
    container.agents_mutations.enable(agent_ref, body.harness)
    container.invalidation.invalidate_all()
    return OkResponse(ok=True)


@router.post("/{agent_ref:path}/disable", response_model=OkResponse)
def disable_agent(
    agent_ref: str,
    body: AgentHarnessRequest,
    container: BackendContainer = Depends(get_container),
) -> OkResponse:
    container.agents_mutations.disable(agent_ref, body.harness)
    container.invalidation.invalidate_all()
    return OkResponse(ok=True)


@router.post("/{agent_ref:path}/set-harnesses", response_model=SetAgentHarnessesResultResponse)
def set_agent_harnesses(
    agent_ref: str,
    body: SetAgentHarnessesRequest,
    container: BackendContainer = Depends(get_container),
) -> SetAgentHarnessesResultResponse:
    succeeded, failed = container.agents_mutations.set_harnesses(agent_ref, body.harnesses)
    container.invalidation.invalidate_all()
    return SetAgentHarnessesResultResponse(
        ok=not failed,
        succeeded=succeeded,
        failed=[
            AgentMutationFailureResponse(harness=harness, error=error) for harness, error in failed
        ],
    )


@router.post(
    "/{agent_ref:path}/adopt",
    response_model=AdoptAgentResponse,
    responses={
        409: {"model": AdoptAgentConflictResponse},
        422: {"model": Union[AdoptAgentValidationResponse, ErrorResponse]},
    },
)
def adopt_agent(
    agent_ref: str,
    body: AdoptAgentRequest | None = None,
    container: BackendContainer = Depends(get_container),
):
    try:
        slug = container.agents_mutations.adopt(agent_ref, body.onConflict if body else None)
    except AgentAdoptionValidationError as error:
        labels = {
            "name": "Agent name",
            "description": "Description",
            "prompt": "System prompt",
        }
        fields = ", ".join(labels[field] for field in error.missing_fields)
        return JSONResponse(
            status_code=422,
            content=AdoptAgentValidationResponse(
                error=(
                    f"This agent is missing required fields: {fields}. "
                    + error.guidance
                ),
                missingFields=list(error.missing_fields),
            ).model_dump(),
        )
    except AgentAdoptConflict as conflict:
        # 409 with both sides: the client asks the user which version wins, then retries
        # with onConflict. Nothing has been mutated at this point.
        return JSONResponse(
            status_code=409,
            content=AdoptAgentConflictResponse(
                error="An agent with this name already exists in the store.",
                slug=conflict.slug,
                storePath=str(conflict.store_path),
                harnessPath=str(conflict.harness_path),
            ).model_dump(),
        )
    container.invalidation.invalidate_all()
    return AdoptAgentResponse(ok=True, ref=slug)


def _structured_frontmatter_values(document: str) -> dict[str, object]:
    """Return nested frontmatter values for lossless client round-trips.

    The detail UI displays compact summaries for mappings and lists. Keep those
    summaries separate from the parsed value so saving another field cannot turn a
    valid Claude ``hooks`` mapping into text such as ``(1 entry)``.
    """
    try:
        metadata, _prompt = split_frontmatter(document)
    except Exception:  # noqa: BLE001 - rendered/non-Markdown detail documents have none
        return {}
    return {
        key: value
        for key, value in metadata.items()
        if isinstance(value, (dict, list))
    }


def _detail(
    detail: AgentDetail,
    *,
    auto_enabled: list[AutoEnabledSkillResponse] | None = None,
    failed: list[AutoEnableFailureResponse] | None = None,
    harness_failures: list[AgentMutationFailureResponse] | None = None,
) -> AgentDetailResponse:
    failed_list = failed or []
    harness_failures_list = harness_failures or []
    structured_metadata = _structured_frontmatter_values(detail.document)
    return AgentDetailResponse(
        ref=detail.ref,
        name=detail.name,
        description=detail.description,
        prompt=detail.prompt,
        role=detail.role,
        harness=detail.harness,
        tools=list(detail.tools),
        document=detail.document,
        storePath=str(detail.store_path) if detail.store_path is not None else None,
        harnesses=[
            AgentHarnessDetailResponse(
                harness=harness.harness,
                label=harness.label,
                logoKey=harness.logo_key,
                state=harness.state,
                detail=harness.detail,
                path=str(harness.path),
                installMethod=harness.install_method,
                installed=harness.installed,
            )
            for harness in detail.harnesses
        ],
        configuration=[
            AgentConfigEntryResponse(
                key=key,
                value=value,
                rawValue=structured_metadata.get(key),
            )
            for key, value in detail.configuration
        ],
        canDelete=detail.can_delete,
        canEdit=detail.can_edit,
        tags=list(detail.tags),
        skills=[
            AgentSkillResponse(slug=s.slug, name=s.name) for s in detail.skills
        ],
        mcpServers=[
            AgentMcpBindingResponse(name=binding.name, mode=binding.mode)
            for binding in detail.mcp_servers
        ],
        color=detail.color,
        model=detail.model,
        effort=detail.effort,
        maxTurns=detail.max_turns,
        isolation=detail.isolation,
        disallowedTools=list(detail.disallowed_tools),
        background=detail.background,
        memory=detail.memory,
        mode=detail.mode,
        spawning=detail.spawning,
        trustProject=detail.trust_project,
        hermesProvider=detail.hermes_provider,
        hermesModel=detail.hermes_model,
        ok=len(failed_list) == 0 and len(harness_failures_list) == 0,
        autoEnabled=auto_enabled or [],
        failed=failed_list,
        harnessFailures=harness_failures_list,
    )


def _require_detail(
    container: BackendContainer,
    ref: str,
    *,
    auto_enabled: list[AutoEnabledSkillResponse] | None = None,
    failed: list[AutoEnableFailureResponse] | None = None,
    harness_failures: list[AgentMutationFailureResponse] | None = None,
) -> AgentDetailResponse:
    detail = container.agents_inventory.detail(ref)
    if detail is None:
        raise MutationError(f"agent not found: {ref}", status=404)
    response = _detail(
        detail,
        auto_enabled=auto_enabled,
        failed=failed,
        harness_failures=harness_failures,
    )
    archive = container.agents_inventory.archive
    response.archived = bool(archive and archive.is_archived("agents", ref))
    return response
