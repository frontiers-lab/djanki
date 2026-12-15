"""Display rows for slot-level revision diffs in the browser UI."""

from __future__ import annotations

import json

from common.zh_variant import convert_markup


def slot_diff_rows(result: dict, variant: str | None) -> list[dict[str, object]]:
    """Return display rows for every slot in a ``diff_revisions`` result.

    The main slot renders as a unified text diff; the properties slot renders
    its semantic per-key changes with old and new JSON values; model changes
    and missing slots are reported instead of being silently omitted, so a
    properties-only edit never looks like "no difference".
    """
    rows: list[dict[str, object]] = []
    for role in sorted(result.get("slots", {})):
        slot = result["slots"][role] or {}
        kind = slot.get("kind", "")
        row: dict[str, object] = {"role": role, "kind": kind, "unified": "", "changes": []}
        if kind == "text":
            # The diff shows source lines; convert their visible text for the
            # reader while leaving link destinations unchanged.
            row["unified"] = convert_markup(slot.get("unified", ""), variant)
        elif kind == "semantic":
            diff = slot.get("diff") or {}
            values = diff.get("values") or {}
            changes = []
            for change_kind in ("added", "removed", "changed"):
                for key in diff.get(change_kind, []):
                    pair = values.get(key) or {}
                    changes.append(
                        {
                            "key": key,
                            "change": change_kind,
                            "old": json.dumps(pair.get("old"), ensure_ascii=False, sort_keys=True),
                            "new": json.dumps(pair.get("new"), ensure_ascii=False, sort_keys=True),
                        }
                    )
            row["changes"] = changes
        elif kind == "model_changed":
            row["old_model"] = slot.get("old_model", "")
            row["new_model"] = slot.get("new_model", "")
        rows.append(row)
    return rows
