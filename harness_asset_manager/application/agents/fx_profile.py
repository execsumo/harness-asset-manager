"""Native fx user profiles: JSON configuration plus a separate Markdown prompt."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from harness_asset_manager.config_document import (
    ConfigDocumentError,
    dump_config_document,
    load_config_document,
)
from harness_asset_manager.errors import MutationError

from .model import AgentDefinition, AgentParseError

PROFILE_FILE = "profile.json"
PROMPT_FILE = "prompt.md"
METADATA_KEY = "fxProfile"


def valid_fx_profile_name(name: str) -> bool:
    return name != "main" and re.fullmatch(r"[a-z0-9_-]{1,64}", name) is not None


@dataclass(frozen=True)
class FxProfile:
    description: str
    prompt: str
    options: Mapping[str, object]

    @classmethod
    def read(cls, path: Path) -> FxProfile:
        prompt_path = path.with_name(PROMPT_FILE)
        try:
            document = load_config_document(path.read_text(encoding="utf-8"), file_format="json")
            raw_prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.is_file() else ""
        except (ConfigDocumentError, OSError, ValueError) as error:
            raise AgentParseError(f"Invalid fx profile: {error}") from error
        description = document.pop("description", None)
        if not isinstance(description, str) or not description.strip():
            raise AgentParseError("fx profiles require a description")
        return cls(description, raw_prompt, document)

    @classmethod
    def from_agent(cls, agent: AgentDefinition) -> FxProfile:
        options = dict(agent.extra_metadata).get(METADATA_KEY, {})
        if not isinstance(options, dict):
            raise MutationError(f"{METADATA_KEY} must be an object", status=400)
        options = dict(options)
        if "tools" not in options and (agent.tools or agent.disallowed_tools):
            aliases = {
                "Bash": "shell", "Read": "read_file", "Glob": "glob_files", "Grep": "grep_files",
                "Edit": "edit_file", "Write": "write_file", "WebFetch": "web_fetch",
                "WebSearch": "web_search", "Agent": "subagent",
            }

            def native(name: str) -> str:
                if name in aliases:
                    return aliases[name]
                if name in aliases.values() or name == "*":
                    return name
                raise MutationError(f"No fx tool mapping for {name!r}; set fxProfile.tools explicitly", status=400)

            allowed = [native(name) for name in agent.tools] if agent.tools else ["*"]
            options["tools"] = (
                [] if "*" in agent.disallowed_tools
                else allowed + [f"!{native(name)}" for name in agent.disallowed_tools]
            )
        description = agent.description or agent.name
        return cls(description, agent.prompt, options)

    def write(self, directory: Path) -> None:
        config = dump_config_document({**self.options, "description": self.description}, file_format="json")
        if len(config.encode("utf-8")) > 64 * 1024 or len(self.prompt.encode("utf-8")) > 256 * 1024:
            raise MutationError("fx profile exceeds the native configuration or prompt size limit", status=400)
        (directory / PROFILE_FILE).write_text(config, encoding="utf-8")
        if self.prompt:
            (directory / PROMPT_FILE).write_text(self.prompt, encoding="utf-8")
