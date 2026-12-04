from __future__ import annotations

from harness_asset_manager.harness import (
    AgentFileBindingProfile,
    HarnessDefinition,
    HarnessKernelService,
)
from harness_asset_manager.harness.contracts import is_cli_available

from .model import AgentTarget


def resolve_agent_targets(
    kernel: HarnessKernelService, *, include_disabled: bool = False
) -> tuple[AgentTarget, ...]:
    """Columns for the agents matrix.

    Deliberately *not* a curated list. Which harnesses appear is decided the same way
    Skills decides it — every harness declaring an agents binding, minus the ones the
    user disabled in settings — so the two pages can never disagree about which
    harnesses exist. Column order follows catalog declaration order, matching Skills.
    """
    enabled = set(kernel.enabled_harness_ids_for_family("agents"))
    targets: list[AgentTarget] = []
    for binding in kernel.bindings_for_family("agents"):
        profile = binding.profile
        if not isinstance(profile, AgentFileBindingProfile):
            continue
        definition = binding.definition
        if not include_disabled and definition.harness not in enabled:
            continue
        targets.append(
            AgentTarget(
                id=definition.harness,
                label=definition.label,
                logo_key=definition.logo_key,
                root_path=profile.resolve_root_path(kernel.context),
                output_dir=profile.resolve_output_dir(kernel.context),
                file_glob=profile.file_glob,
                render_format=profile.render_format,
                docs_url=profile.docs_url,
                installed=_is_installed(kernel, definition, profile),
                unavailable_reason=profile.unavailable_reason,
            )
        )
    return tuple(targets)


def target_by_id(targets: tuple[AgentTarget, ...], target_id: str) -> AgentTarget | None:
    return next((target for target in targets if target.id == target_id), None)


def _is_installed(
    kernel: HarnessKernelService, definition: HarnessDefinition, profile: AgentFileBindingProfile
) -> bool:
    if is_cli_available(definition.install_probe, path=kernel.context.env.get("PATH")):
        return True
    if profile.availability == "cli_or_app":
        skills_binding = definition.binding_for("skills")
        app_probes = getattr(skills_binding, "app_probe_paths", ())
        if any(resolver(kernel.context).exists() for resolver in app_probes):
            return True
    # HAM creates harness roots while managing other asset families. An empty root
    # therefore does not prove that the harness is installed. A real agent file does:
    # it is the agent-family equivalent of a discovered config file.
    output_dir = profile.resolve_output_dir(kernel.context)
    return any(
        path.is_file() or path.is_symlink()
        for path in output_dir.glob(profile.file_glob)
    )


__all__ = ["resolve_agent_targets", "target_by_id"]
