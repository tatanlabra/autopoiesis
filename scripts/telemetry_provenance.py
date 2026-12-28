"""Shared provenance predicates for operational and synthetic telemetry."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_SYNTHETIC_SOURCES = frozenset({"eval_harness"})


def _normalized(value: Any) -> str:
    return str(value or "").strip().lower()


def is_synthetic_evaluation_event(event: Mapping[str, Any] | object) -> bool:
    """Return true for current or legacy synthetic evaluation telemetry.

    Missing provenance remains operational for backward compatibility. Known
    synthetic markers always win over a conflicting operational marker.
    """
    if not isinstance(event, Mapping):
        return False
    if event.get("operational_usage") is False:
        return True
    if _normalized(event.get("measurement_kind")).startswith("synthetic"):
        return True
    if _normalized(event.get("source")) in _SYNTHETIC_SOURCES:
        return True
    if _normalized(event.get("event_type")).startswith("eval_harness"):
        return True
    metadata = event.get("metadata")
    return isinstance(metadata, Mapping) and (
        _normalized(metadata.get("source")) in _SYNTHETIC_SOURCES
        or _normalized(metadata.get("measurement_kind")).startswith("synthetic")
        or metadata.get("operational_usage") is False
    )


def is_operational_quota_event(event: Mapping[str, Any] | object) -> bool:
    """Accept quota events unless their provenance identifies a synthetic eval."""
    return isinstance(event, Mapping) and not is_synthetic_evaluation_event(event)


def is_operational_model_event(event: Mapping[str, Any] | object) -> bool:
    """Accept model events unless their provenance identifies a synthetic eval."""
    return isinstance(event, Mapping) and not is_synthetic_evaluation_event(event)
