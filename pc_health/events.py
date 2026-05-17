"""Windows Event Log reader: filters hardware-relevant System log entries via PowerShell's Get-WinEvent."""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from pc_health.config import EVENT_LOG_LOOKBACK_HOURS


_HEADLINE_CATEGORIES = ("WHEA", "BSOD", "UnexpectedShutdown", "Disk", "Filesystem")


_PS_SCRIPT_TEMPLATE = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$e = Get-WinEvent -FilterHashtable @{
    LogName='System'
    Level=1,2,3
    StartTime=(Get-Date).AddHours(-__HOURS__)
    ProviderName='WHEA-Logger','Microsoft-Windows-Kernel-Power','Microsoft-Windows-Kernel-PnP','Microsoft-Windows-Disk','disk','Ntfs','Microsoft-Windows-Ntfs','nvlddmkm','BugCheck'
} -ErrorAction SilentlyContinue | Select-Object @{N='TimeCreated';E={$_.TimeCreated.ToString('o')}}, Id, LevelDisplayName, ProviderName, LogName, Message
$e | ConvertTo-Json -Depth 3 -Compress
"""


@dataclass(frozen=True)
class HardwareEvent:
    """One hardware-relevant Windows Event Log entry. `timestamp` is timezone-aware (local offset from PS)."""

    timestamp: datetime
    event_id: int
    level: str
    provider: str
    log_name: str
    message: str
    category: str


def _categorize(provider: str, event_id: int) -> str:
    if provider == "WHEA-Logger":
        return "WHEA"
    if provider == "Microsoft-Windows-Kernel-Power" and event_id == 41:
        return "UnexpectedShutdown"
    if provider == "BugCheck" or event_id == 1001:
        return "BSOD"
    if provider in ("disk", "Microsoft-Windows-Disk"):
        return "Disk"
    if provider in ("Ntfs", "Microsoft-Windows-Ntfs"):
        return "Filesystem"
    if provider == "nvlddmkm":
        return "GpuDriver"
    if provider == "Microsoft-Windows-Kernel-PnP":
        return "DeviceChange"
    return "Other"


def fetch_hardware_events(
    hours: int = EVENT_LOG_LOOKBACK_HOURS,
    timeout: float = 30.0,
) -> list[HardwareEvent]:
    script = _PS_SCRIPT_TEMPLATE.replace("__HOURS__", str(hours))
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
        )
    except FileNotFoundError as e:
        raise RuntimeError("powershell.exe not found — verify PATH.") from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"powershell.exe timed out after {timeout}s") from e

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        raise RuntimeError(f"powershell.exe failed (exit {proc.returncode}): {stderr or '<no stderr>'}")

    if not proc.stdout.strip():
        return []

    parsed = json.loads(proc.stdout)
    if isinstance(parsed, dict):
        parsed = [parsed]

    events = []
    for e in parsed:
        eid = int(e["Id"])
        events.append(HardwareEvent(
            timestamp=datetime.fromisoformat(e["TimeCreated"]),
            event_id=eid,
            level=e["LevelDisplayName"],
            provider=e["ProviderName"],
            log_name=e["LogName"],
            message=e.get("Message") or "",
            category=_categorize(e["ProviderName"], eid),
        ))
    events.sort(key=lambda x: x.timestamp, reverse=True)
    return events


def _truncate_msg(msg: str, limit: int = 200) -> str:
    flat = msg.replace("\r\n", " ").replace("\n", " ")
    if len(flat) > limit:
        return flat[: limit - 3] + "..."
    return flat


def _format_event_line(e: HardwareEvent) -> str:
    ts_str = e.timestamp.strftime("%Y-%m-%d %H:%M:%S")
    lvl = f"[{e.level}]"
    return f"{lvl:<11} {e.category:<18} {ts_str}  {e.provider}  ID {e.event_id}"


def _headline(events: list[HardwareEvent]) -> str:
    cats = Counter(e.category for e in events)
    counts = [(c, cats.get(c, 0)) for c in _HEADLINE_CATEGORIES]
    if all(v == 0 for _, v in counts):
        return "Headline: clean window — no critical hardware events"
    counts.sort(key=lambda x: x[1] == 0)
    parts = [f"{v} {c}" for c, v in counts]
    return f"Headline: {', '.join(parts)} in window"


def main() -> None:
    events = fetch_hardware_events()
    if not events:
        print(f"No hardware events in the last {EVENT_LOG_LOOKBACK_HOURS} hours — clean window.")
        return
    print(f"Pulled {len(events)} hardware events from the last {EVENT_LOG_LOOKBACK_HOURS} hours")
    for e in events:
        print()
        print(_format_event_line(e))
        print(f"  {_truncate_msg(e.message)}")
    print()
    print(_headline(events))


if __name__ == "__main__":
    main()
