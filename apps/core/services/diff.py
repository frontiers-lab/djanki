"""Revision comparison: slot-level diffs for the API and the web UI."""

from __future__ import annotations

import difflib
import json

from apps.core.constants import ContentModel


def _text_unified_diff(old_text: str, new_text: str) -> str:
    """Return a unified diff between two text bodies."""
    return "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile="a/main",
            tofile="b/main",
        )
    )


def _properties_semantic_diff(old_properties: dict, new_properties: dict) -> dict:
    """Compare properties per top-level key.

    Returns ``added``/``removed``/``changed`` key lists. Nested values are compared
    by JSON equality, so a change anywhere in a subtree flags the top-level key.
    """
    old_keys = set(old_properties)
    new_keys = set(new_properties)
    changed = [key for key in old_keys & new_keys if old_properties[key] != new_properties[key]]
    return {
        "added": sorted(new_keys - old_keys),
        "removed": sorted(old_keys - new_keys),
        "changed": sorted(changed),
        # Old/new values per differing key so browser diffs can show what
        # actually changed, not just which top-level keys moved.
        "values": {
            key: {"old": old_properties.get(key), "new": new_properties.get(key)}
            for key in sorted((new_keys ^ old_keys) | set(changed))
        },
    }


def diff_revisions(old, new) -> dict:
    """Build the slot-level comparison between two revisions.

    Text slots produce a unified diff; JSON slots (properties) produce a semantic
    per-key comparison. Dissimilar content models are reported as incompatible
    instead of diffing raw text across models.
    """
    old_state = {slot.role: slot.content for slot in old.slots.select_related("content")}
    new_state = {slot.role: slot.content for slot in new.slots.select_related("content")}

    result: dict = {
        "from": {"revid": old.pk, "slug": old.slug},
        "to": {"revid": new.pk, "slug": new.slug},
        "slots": {},
    }

    for role in sorted(set(old_state) | set(new_state)):
        old_content = old_state.get(role)
        new_content = new_state.get(role)
        slot_result: dict = {}

        if old_content is None or new_content is None:
            slot_result["kind"] = "missing_slot"
        elif old_content.content_model != new_content.content_model:
            slot_result["kind"] = "model_changed"
            slot_result["old_model"] = old_content.content_model
            slot_result["new_model"] = new_content.content_model
        elif old_content.content_model == ContentModel.JSON:
            slot_result["kind"] = "semantic"
            try:
                slot_result["diff"] = _properties_semantic_diff(
                    json.loads(old_content.data),
                    json.loads(new_content.data),
                )
            except json.JSONDecodeError:
                slot_result["kind"] = "text"
                slot_result["unified"] = _text_unified_diff(
                    old_content.data,
                    new_content.data,
                )
        else:
            slot_result["kind"] = "text"
            slot_result["unified"] = _text_unified_diff(old_content.data, new_content.data)

        result["slots"][role] = slot_result
    return result
