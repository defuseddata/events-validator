"""
Dirty-draft detection for the Builder.

The Builder keeps the schema being edited in session state. When the user loads a schema
or saves it, the current state becomes the "clean" baseline (`mark_builder_clean`). A draft
is dirty when the state no longer equals that baseline, i.e. there are unsaved changes that
a workspace switch would discard. Without a baseline (nothing loaded or saved yet in this
session), the draft is dirty only if the user has entered real content.
"""

import copy
from collections.abc import Mapping

import streamlit as st

BASELINE_KEY = "builder_draft_baseline"

# Schema ids the Builder always rewrites from event_name / schema_version on every render.
# They are not user content, so they must not make an empty draft look dirty.
_CORE_FIELD_IDS = (0, 1)
_CORE_KEYS = ("event_name", "version")  # the keys export_schema gives fields 0 and 1


def snapshot(state: Mapping) -> dict:
    """Deep copy of the fields that make up the draft, read from `state`.

    The core fields 0 and 1 are left out of `schema`: the Builder rewrites them on every render
    (without the `description` a loaded schema has), so they would make a just-loaded schema look
    changed. Their content is compared through `event_name` and `schema_version` instead.
    """
    event_name = state.get("event_name")
    schema_version = state.get("schema_version")
    schema = state.get("schema") or {}
    return {
        "event_name": "" if event_name is None else str(event_name).strip(),
        "schema": _as_saved({k: v for k, v in schema.items() if k not in _CORE_FIELD_IDS}),
        "schema_version": 0 if schema_version is None else copy.deepcopy(schema_version),
    }


def _as_saved(fields: dict):
    """The fields as Save would write them. Rendering rewrites some fields without changing the
    saved file (a boolean True becomes "true", an empty value is dropped, a regex field loses its
    value), and fields that are collapsed are not rendered at all, so the raw state is no measure
    of an edit. Save leaves out fields without a name, so those are compared as they are: a field
    being built is still unsaved work. So is a field that cannot be exported yet."""
    from helpers.helpers import export_schema  # helpers imports this module
    try:
        exported = export_schema(fields)
    except (AttributeError, KeyError, TypeError, ValueError):
        return copy.deepcopy(fields)
    exported.pop("event_name", None)  # the empty core entries export_schema always adds
    exported.pop("version", None)
    unnamed = {}  # compared as they are: left out of the export above
    for field_id, field in fields.items():
        # A field named like a core entry was dropped together with it.
        if not _named(field) or str(field.get("key") or "").strip() in _CORE_KEYS:
            unnamed[field_id] = field
        for nested_id, nested in (field.get("nestedSchema") or {}).items():
            if not _named(nested):
                unnamed[(field_id, nested_id)] = nested
    # Deep copies: the export shares lists and dicts with the live state.
    return copy.deepcopy({"saved": exported, "unnamed": unnamed})


def _named(field) -> bool:
    return bool(str(field.get("key") or "").strip()) if isinstance(field, Mapping) else True


def mark_builder_clean() -> None:
    """Record the current Builder state as saved (loaded from storage or successfully saved)."""
    st.session_state[BASELINE_KEY] = snapshot(st.session_state)


def is_builder_draft_dirty() -> bool:
    """True when the Builder has changes that have not been saved."""
    baseline = st.session_state.get(BASELINE_KEY)
    if baseline is not None:
        return snapshot(st.session_state) != baseline
    schema = st.session_state.get("schema") or {}
    has_fields = any(key not in _CORE_FIELD_IDS for key in schema)
    event_name = st.session_state.get("event_name")
    return has_fields or bool(event_name and str(event_name).strip())
