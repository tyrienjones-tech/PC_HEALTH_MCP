"""Snapshot-directory helpers: read current.json, walk historical snapshot files, freshness/sampling utilities. Pure logic — no MCP awareness."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from pc_health.config import SNAPSHOT_DIR


LIVE_MAX_AGE_SEC = 120     # 2x FAST_POLL_SEC
SLOW_MAX_AGE_SEC = 7200    # 2x SLOW_POLL_SEC


def read_current() -> dict:
    """Read SNAPSHOT_DIR/current.json. Raises FileNotFoundError if missing."""
    path = SNAPSHOT_DIR / "current.json"
    if not path.exists():
        raise FileNotFoundError(
            f"current.json not found at {path} — is the aggregator running?"
        )
    return json.loads(path.read_text(encoding="utf-8"))


def list_drives_from_current() -> list[dict]:
    """Extract drive metadata from current.json's smart tier. Returns list of dicts: stable_id, model, serial, device_path, drive_type. stable_id = f'{model}:{serial}'. WWN-based id is a future enhancement — trivial to swap in later."""
    current = read_current()
    smart = current.get("smart") or {}
    drives = smart.get("drives") or []
    out: list[dict] = []
    for d in drives:
        model = d.get("model", "")
        serial = d.get("serial", "")
        out.append({
            "stable_id": f"{model}:{serial}",
            "model": model,
            "serial": serial,
            "device_path": d.get("device", ""),
            "drive_type": d.get("drive_type", ""),
        })
    return out


def walk_window(tier: str, start: datetime, end: datetime) -> Iterator[Path]:
    """Yield snapshot file Paths in [start, end] for tier ∈ {live, smart, events}. Walks <tier>/<YYYY-MM-DD>/ folders that intersect the window — handles midnight crossings. Files filtered by captured_at parsed from JSON content (not filename — filename is approximate). Yields in ascending captured_at order. Callers should pass tz-aware datetimes."""
    tier_dir = SNAPSHOT_DIR / tier
    if not tier_dir.exists():
        return

    start_local = start.astimezone()
    end_local = end.astimezone()

    candidates: list[tuple[datetime, Path]] = []
    current_date = start_local.date()
    while current_date <= end_local.date():
        day_dir = tier_dir / current_date.strftime("%Y-%m-%d")
        if day_dir.exists():
            for file_path in sorted(day_dir.glob("*.json")):
                try:
                    data = json.loads(file_path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    continue
                captured_at = data.get("captured_at")
                if not captured_at:
                    continue
                try:
                    ts = datetime.fromisoformat(captured_at)
                except (ValueError, TypeError):
                    continue
                if start <= ts <= end:
                    candidates.append((ts, file_path))
        current_date += timedelta(days=1)

    candidates.sort(key=lambda x: x[0])
    for _, path in candidates:
        yield path


def read_snapshot(path: Path) -> dict:
    """Load a snapshot JSON file."""
    return json.loads(path.read_text(encoding="utf-8"))


def sample_evenly(items: list, max_count: int) -> list:
    """If len(items) <= max_count, return items unchanged. Otherwise return max_count items spaced evenly across input range, always preserving the first and last."""
    n = len(items)
    if n <= max_count:
        return list(items)
    if max_count <= 0:
        return []
    if max_count == 1:
        return [items[0]]
    indices: list[int] = []
    seen: set[int] = set()
    for i in range(max_count):
        idx = round(i * (n - 1) / (max_count - 1))
        if idx not in seen:
            seen.add(idx)
            indices.append(idx)
    return [items[i] for i in indices]


def freshness(captured_at: str | None, max_age_seconds: int) -> str:
    """'fresh' if captured_at within max_age_seconds of now (timezone-aware). 'stale' if older. 'no_recent_capture' if captured_at is None or unparseable."""
    if not captured_at:
        return "no_recent_capture"
    try:
        ts = datetime.fromisoformat(captured_at)
    except (ValueError, TypeError):
        return "no_recent_capture"
    now = datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.astimezone()
    age = (now - ts).total_seconds()
    return "fresh" if age <= max_age_seconds else "stale"
