"""Bounded text excerpts for local project transfer review."""

import re
from difflib import unified_diff
from pathlib import PurePosixPath
from unicodedata import category

_MAX_TEXT_BYTES = 32 * 1024
_MAX_INPUT_LINES = 1000
_MAX_DIFF_LINES = 160
_MAX_DIFF_BYTES = 12 * 1024
_TEXT_SUFFIXES = {
    ".md", ".txt", ".rst", ".adoc",
    ".sh", ".bash", ".zsh", ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".rb", ".go", ".rs",
}
_PRIVATE_PATH_PARTS = {"config", "configs", "configuration", "credentials", "settings", "secrets"}


def text_file_diff(path: PurePosixPath, before: bytes, after: bytes, budget: int) -> str | None:
    """Return a small unified diff for changed text assets, or use metadata alone."""
    if (
        before == after or max(len(before), len(after)) > _MAX_TEXT_BYTES
        or path.suffix.lower() not in _TEXT_SUFFIXES
        or any(
            part.startswith(".") or _PRIVATE_PATH_PARTS.intersection(re.split(r"[._-]", part.lower()))
            for part in path.parts[1:]
        )
    ):
        return None
    try:
        old, new = (content.decode("utf-8") for content in (before, after))
    except UnicodeError:
        return None
    if any(character not in "\t\r\n" and category(character) in {"Cc", "Cf"} for text in (old, new) for character in text):
        return None
    old_lines, new_lines = (text.splitlines(keepends=True) for text in (old, new))
    if max(len(old_lines), len(new_lines)) > _MAX_INPUT_LINES:
        return None
    remaining = min(budget, _MAX_DIFF_BYTES)
    lines = []
    for index, line in enumerate(unified_diff(old_lines, new_lines, "before", "after", n=2, lineterm="")):
        if index >= 2 and line.startswith((" ", "+", "-")):
            if line.endswith("\n"):
                line = line[:-1]
            else:
                line += "\n\\ No newline at end of file"
            line = line.replace("\r", "\\r")
        remaining -= len(line.encode("utf-8")) + 1
        if remaining < 0 or len(lines) >= _MAX_DIFF_LINES:
            return None
        lines.append(line)
    return "\n".join(lines) if lines else None
