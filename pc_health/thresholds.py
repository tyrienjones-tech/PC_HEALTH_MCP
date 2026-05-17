"""Authored thresholds for sensors whose source data does NOT carry them in-band.

What's here:
    - CPU package temperature warning / critical (default + per-model overrides)
    - SATA SSD temperature warning / critical
    - NVMe percentage_used (SSD wear) warning / critical

What's deliberately NOT here — these are read in-band from each source and
should be consumed directly from the data layer, not duplicated here:
    - NVMe WCTEMP / CCTEMP (smartctl JSON nvme_smart_health_information_log)
    - GPU slowdown / shutdown thresholds (nvidia-smi temperature.gpu.tlimit.*)
    - ATA pre-fail attribute THRESH values (ata_smart_attributes.table[].thresh)

The .toml is read once per process via tomllib and cached with lru_cache."""

from __future__ import annotations

import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any

from pc_health.config import APP_DIR


# Resolved location of thresholds.toml, derived from config.APP_DIR — do not hardcode.
THRESHOLDS_PATH: Path = APP_DIR / "pc_health" / "thresholds.toml"


@lru_cache(maxsize=1)
def load() -> dict[str, Any]:
    """Read and parse thresholds.toml. Cached: the file is opened at most once per process. Raises FileNotFoundError naming the expected path if the file is missing."""
    if not THRESHOLDS_PATH.exists():
        raise FileNotFoundError(f"thresholds.toml not found at {THRESHOLDS_PATH}")
    with THRESHOLDS_PATH.open("rb") as f:
        return tomllib.load(f)


def cpu_package_threshold(cpu_model: str) -> dict[str, int]:
    """Return CPU package temp thresholds for the given CPU model string.

    Walks `cpu_package_temp.by_model` in order; the first entry whose `match` value is a
    case-sensitive substring of `cpu_model` wins. No match → defaults from the section.
    Returns {"warning_c": int, "critical_c": int}."""
    section = load()["cpu_package_temp"]
    for entry in section.get("by_model", []):
        if entry["match"] in cpu_model:
            return {"warning_c": entry["warning_c"], "critical_c": entry["critical_c"]}
    return {
        "warning_c": section["default_warning_c"],
        "critical_c": section["default_critical_c"],
    }


def sata_ssd_threshold() -> dict[str, int]:
    """Return SATA SSD temp thresholds: {"warning_c": int, "critical_c": int}."""
    section = load()["sata_ssd_temp"]
    return {
        "warning_c": section["default_warning_c"],
        "critical_c": section["default_critical_c"],
    }


def nvme_percentage_used_threshold() -> dict[str, int]:
    """Return NVMe percentage_used (SSD wear) thresholds: {"warning_pct": int, "critical_pct": int}."""
    section = load()["nvme_percentage_used"]
    return {
        "warning_pct": section["warning_pct"],
        "critical_pct": section["critical_pct"],
    }
