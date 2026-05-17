"""MCP server exposing five read-only tools backed by the snapshot directory. Run via `python -m mcp_server`."""

from __future__ import annotations

from datetime import datetime, timedelta

from mcp.server.fastmcp import FastMCP

from mcp_server import snapshots
from pc_health.config import EVENT_LOG_LOOKBACK_HOURS


mcp = FastMCP("pc_health")


@mcp.tool()
def list_drives() -> dict:
    """List drives with stable IDs. Resolves human refs like 'my SATA drive' to the canonical stable_id used by get_smart_history."""
    current = snapshots.read_current()
    return {
        "drives": snapshots.list_drives_from_current(),
        "source_captured_at": current.get("captured_at"),
    }


@mcp.tool()
def get_current_health() -> dict:
    """Single-call snapshot of all three tiers. The bread-and-butter call. Returns the full current.json with per-tier freshness annotations."""
    current = snapshots.read_current()
    live = current.get("live") or {}
    smart = current.get("smart") or {}
    events = current.get("events") or {}
    return {
        "data": current,
        "freshness": {
            "live":   snapshots.freshness(live.get("captured_at"),   snapshots.LIVE_MAX_AGE_SEC),
            "smart":  snapshots.freshness(smart.get("captured_at"),  snapshots.SLOW_MAX_AGE_SEC),
            "events": snapshots.freshness(events.get("captured_at"), snapshots.SLOW_MAX_AGE_SEC),
        },
        "captured_at": current.get("captured_at"),
    }


@mcp.tool()
def get_recent_live(minutes: int = 60) -> dict:
    """Live snapshots within the last N minutes, for trend reasoning."""
    end = datetime.now().astimezone()
    start = end - timedelta(minutes=minutes)
    paths = list(snapshots.walk_window("live", start, end))
    snaps = [snapshots.read_snapshot(p) for p in paths]
    return {
        "snapshots": snaps,
        "window_minutes": minutes,
        "count": len(snaps),
    }


@mcp.tool()
def get_smart_history(stable_id: str, days: int = 90, max_samples: int = 90) -> dict:
    """Drive-specific SMART history. Walks smart/<date>/ folders in the window, filters to the matching drive, samples evenly to max_samples."""
    end = datetime.now().astimezone()
    start = end - timedelta(days=days)
    paths = list(snapshots.walk_window("smart", start, end))

    samples: list[dict] = []
    drive_type: str | None = None
    for path in paths:
        snap = snapshots.read_snapshot(path)
        captured_at = snap.get("captured_at")
        for d in snap.get("drives") or []:
            sid = f"{d.get('model', '')}:{d.get('serial', '')}"
            if sid == stable_id:
                samples.append({"captured_at": captured_at, "drive": d})
                drive_type = d.get("drive_type")
                break

    sampled = snapshots.sample_evenly(samples, max_samples)
    return {
        "stable_id": stable_id,
        "drive_type": drive_type,
        "samples": sampled,
        "window_days": days,
        "max_samples": max_samples,
        "actual_count": len(sampled),
    }


@mcp.tool()
def get_recent_events(hours: int = 24) -> dict:
    """Hardware events from Windows Event Log within the time window. Reads the latest events snapshot (which already covers EVENT_LOG_LOOKBACK_HOURS) and filters by timestamp."""
    current = snapshots.read_current()
    events_snap = current.get("events") or {}
    all_events = events_snap.get("events") or []
    headline = events_snap.get("headline") or ""

    effective_hours = min(hours, EVENT_LOG_LOOKBACK_HOURS)
    threshold = datetime.now().astimezone() - timedelta(hours=effective_hours)

    filtered: list[dict] = []
    for e in all_events:
        ts_str = e.get("timestamp")
        if not ts_str:
            continue
        try:
            ts = datetime.fromisoformat(ts_str)
        except (ValueError, TypeError):
            continue
        if ts >= threshold:
            filtered.append(e)

    filtered.sort(key=lambda x: x.get("timestamp", ""))

    return {
        "events": filtered,
        "headline": headline,
        "window_hours": hours,
        "effective_window_hours": effective_hours,
        "count": len(filtered),
    }
