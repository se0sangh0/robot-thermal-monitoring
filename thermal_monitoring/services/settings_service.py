"""Validate and persist the dashboard's local operating settings."""

from __future__ import annotations

import os
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from ..config import resolve_runtime_path, save_collection_config, validate_config


@dataclass
class SettingsPlan:
    candidate: object
    capture_runtime_changed: bool


@dataclass(frozen=True)
class SettingsSaveResult:
    candidate: object
    capture_runtime_changed: bool


def build_settings_plan(
    current, *, camera_ip: str, dataset_value: str, baseline: float,
    warning_delta: float, critical_delta: float, requested_backend: bool,
    factory_mode: bool,
) -> SettingsPlan:
    """Build a separate candidate without modifying the live configuration."""
    dataset_path = str(resolve_runtime_path(dataset_value))
    candidate = deepcopy(current)
    candidate.camera.ip = camera_ip
    candidate.paths.dataset_dir = dataset_path
    candidate.paths.overlay_dir = str(Path(dataset_path) / "overlay")
    candidate.roi.baseline_temp = float(baseline)
    candidate.roi.warning_delta = float(warning_delta)
    candidate.roi.critical_delta = float(critical_delta)
    candidate.backend.enabled = current.backend.enabled if factory_mode else requested_backend
    capture_runtime_changed = (
        camera_ip != current.camera.ip
        or dataset_path != str(resolve_runtime_path(current.paths.dataset_dir))
        or candidate.backend.enabled != current.backend.enabled
    )
    return SettingsPlan(candidate, capture_runtime_changed)


def save_settings(plan: SettingsPlan) -> SettingsSaveResult:
    """Save locally; the caller updates its live settings only after success."""
    candidate = plan.candidate
    validate_config(candidate, collection_mode=True)
    os.makedirs(candidate.paths.dataset_dir, exist_ok=True)
    os.makedirs(candidate.paths.overlay_dir, exist_ok=True)
    save_collection_config(candidate, require_unchanged=True)
    return SettingsSaveResult(candidate, plan.capture_runtime_changed)
