"""An isolated strict JSON patch experiment using the existing document parser."""
from __future__ import annotations

import json
import unittest

from harness_asset_manager.config_document import (
    JsoncDocument,
    _scan_shape,
    load_config_document,
)
from harness_asset_manager.harness.catalog import PROJECT_CAPABILITIES

ALLOWED = frozenset(
    key for capability in PROJECT_CAPABILITIES for key in capability.preference_keys
)


def strict_object(source: bytes) -> tuple[str, dict[str, object]]:
    def unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key.")
            result[key] = value
        return result

    def reject_constant(_value: str) -> object:
        raise ValueError("Invalid JSON number.")

    text = source.decode("utf-8")
    value = json.loads(text, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    if any(type(value[key]) is not bool for key in ALLOWED if key in value):
        raise ValueError("Expected Boolean preference values.")
    return text, value


def patch_selected(source: bytes, destination: bytes | None, keys: tuple[str, ...]) -> bytes:
    if not keys or len(set(keys)) != len(keys) or not set(keys).issubset(ALLOWED):
        raise ValueError("Expected distinct allowed preference keys.")
    _, source_object = strict_object(source)
    text, old = strict_object(destination if destination is not None else b"{}\n")
    if any(key not in source_object for key in keys):
        raise ValueError("Selected preference is absent at the source.")
    document = load_config_document(text, file_format="json")
    assert isinstance(document, JsoncDocument)
    shape = _scan_shape(text)
    old_members = {member.key: member.value for member in shape.members}

    # The ordinary renderer may normalize whitespace around the final brace.
    # Reuse the document parser's spans and splice only selected value bytes
    # and the bytes necessary to insert new members.
    edits: list[tuple[int, int, str]] = []
    additions: list[str] = []
    for key in sorted(keys):
        value = source_object[key]
        if key not in old:
            additions.append(f"{json.dumps(key)}: {json.dumps(value)}")
        elif document[key] != value:
            span = old_members[key]
            edits.append((span.start, span.end, json.dumps(value)))
    if additions:
        end = shape.members[-1].value.end if shape.members else shape.start + 1
        prefix = ", " if shape.members else ""
        edits.append((end, end, prefix + ", ".join(additions)))
    for start, end, change in sorted(edits, reverse=True):
        text = text[:start] + change + text[end:]
    return text.encode("utf-8")


class ProjectSettingsProofTests(unittest.TestCase):
    def test_existing_top_level_boolean_preserves_every_other_byte(self) -> None:
        original = (
            b' \r\n{\t"showTurn\\u0044uration" \t: false  ,\r\n'
            b'  "env": { "TOKEN": "fixture-placeholder" },\r\n'
            b'  "nested" : [{"showTurnDuration": false}, "\xc3\xa9", 1e+02] \t\r\n}\r\n '
        )
        patched = patch_selected(b'{"showTurnDuration":true}', original, ("showTurnDuration",))
        self.assertEqual(patched, original.replace(b": false  ,", b": true  ,", 1))
        self.assertEqual(patch_selected(b'{"showTurnDuration":true}', patched, ("showTurnDuration",)), patched)
        self.assertEqual(patch_selected(b'{"showTurnDuration":false}', patched, ("showTurnDuration",)), original)
        document = load_config_document(original.decode("utf-8"), file_format="json")
        document["showTurnDuration"] = True
        assert isinstance(document, JsoncDocument)
        self.assertNotEqual(document.dumps().encode("utf-8"), patched)

    def test_insert_and_missing_target(self) -> None:
        source = b'{"showTurnDuration":true,"spinnerTipsEnabled":false,"env":{"TOKEN":"source-fixture"}}'
        keys = ("showTurnDuration", "spinnerTipsEnabled")
        original = b'{ "mcpServers" : { "demo" : "\\/tmp" }   \r\n}\r\n'
        inserted = b', "showTurnDuration": true, "spinnerTipsEnabled": false'
        self.assertEqual(
            patch_selected(source, original, keys),
            original.replace(b" }   ", b" }" + inserted + b"   ", 1),
        )
        self.assertEqual(patch_selected(source, b"{ \r\n }", keys), b"{" + inserted[2:] + b" \r\n }")
        self.assertEqual(patch_selected(source, None, keys), b"{" + inserted[2:] + b"}\n")

    def test_invalid_document_or_value_on_either_side_is_refused(self) -> None:
        valid = b'{"showTurnDuration":true}'
        for invalid in (
            b"[]", b"null", b"{}", b'{"showTurnDuration":1}', b'{"showTurnDuration":"true"}',
            b'{"showTurnDuration":null}', b'{"showTurnDuration":false,"showTurnDuration":true}',
            b'{"showTurnDuration":true,"nested":{"x":1,"\\u0078":2}}',
            b'{"showTurnDuration":true,"nested":NaN}',
            b'{"showTurnDuration":true,}', b'{"showTurnDuration":true/*invalid*/}', b"\xff",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                patch_selected(invalid, valid, ("showTurnDuration",))
            if invalid != b"{}":
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    patch_selected(valid, invalid, ("showTurnDuration",))
        for keys in ((), ("env",), ("showTurnDuration", "showTurnDuration")):
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                patch_selected(valid, valid, keys)
