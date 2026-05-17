"""LibreHardwareMonitor live-sensor reader: pulls the localhost web-server JSON tree and flattens it to SensorReading rows."""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from dataclasses import dataclass, replace

from pc_health.config import LHM_TIMEOUT_SEC, LHM_URL
from pc_health.thresholds import cpu_package_threshold


@dataclass(frozen=True)
class SensorReading:
    """One flattened sensor reading. `path` is " > "-joined, e.g. "Sensor > USER > <CPU model> > Temperatures > Core Max". The `is_over_warning` / `is_over_critical` flags are None when no threshold is authored for this sensor (the default — most readings); True/False otherwise."""

    path: str
    name: str
    group: str
    hardware: str
    value: float | None
    min: float | None
    max: float | None
    unit: str
    is_over_warning: bool | None = None
    is_over_critical: bool | None = None


def _parse_value(s: str) -> tuple[float | None, str]:
    if not s or s == "-":
        return None, ""
    parts = s.split(None, 1)
    try:
        v = float(parts[0])
    except ValueError:
        return None, ""
    unit = parts[1].strip() if len(parts) > 1 else ""
    if math.isnan(v):
        return None, unit
    return v, unit


def _parse_numeric(s: str) -> float | None:
    if not s or s == "-":
        return None
    parts = s.split(None, 1)
    try:
        v = float(parts[0])
    except ValueError:
        return None
    if math.isnan(v):
        return None
    return v


def _walk(node: dict, trail: list[str], out: list[SensorReading]) -> None:
    children = node.get("Children") or []
    if not children:
        value_str = node.get("Value") or ""
        if not value_str:
            return
        value, unit = _parse_value(value_str)
        minimum = _parse_numeric(node.get("Min") or "")
        maximum = _parse_numeric(node.get("Max") or "")
        out.append(SensorReading(
            path=" > ".join(trail),
            name=trail[-1] if trail else "",
            group=trail[-2] if len(trail) >= 2 else "",
            hardware=trail[2] if len(trail) >= 3 else "",
            value=value,
            min=minimum,
            max=maximum,
            unit=unit,
        ))
        return
    for child in children:
        _walk(child, trail + [child.get("Text", "")], out)


def fetch_sensors_raw(url: str = LHM_URL, timeout: float = LHM_TIMEOUT_SEC) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            payload = resp.read()
    except urllib.error.URLError as e:
        raise RuntimeError(
            f"Could not reach LibreHardwareMonitor at {url}.\n"
            f"  * Open LibreHardwareMonitor.exe\n"
            f"  * Enable Options -> Remote Web Server -> Run\n"
            f"  * Confirm port 8085\n"
            f"Original error: {e}"
        ) from e
    return json.loads(payload)


def _apply_cpu_package_flags(readings: list[SensorReading]) -> list[SensorReading]:
    """For readings matching the CPU package temperature rule, return new SensorReading instances with is_over_warning / is_over_critical populated from thresholds.cpu_package_threshold(hardware). All other readings pass through unchanged."""
    out: list[SensorReading] = []
    for r in readings:
        if r.group == "Temperatures" and r.name == "CPU Package" and r.value is not None:
            thr = cpu_package_threshold(r.hardware)
            out.append(replace(
                r,
                is_over_warning=r.value >= thr["warning_c"],
                is_over_critical=r.value >= thr["critical_c"],
            ))
        else:
            out.append(r)
    return out


def fetch_sensors(url: str = LHM_URL, timeout: float = LHM_TIMEOUT_SEC) -> list[SensorReading]:
    root = fetch_sensors_raw(url=url, timeout=timeout)
    readings: list[SensorReading] = []
    _walk(root, [root.get("Text", "")], readings)
    return _apply_cpu_package_flags(readings)


def _fmt_value(r: SensorReading) -> str:
    if r.value is None:
        return f"- {r.unit}".rstrip()
    return f"{r.value} {r.unit}".rstrip()


def main() -> None:
    readings = fetch_sensors()
    print(f"Pulled {len(readings)} sensor readings from {LHM_URL}")
    for group in ("Temperatures", "Powers", "Fans", "Load", "Clocks"):
        matching = [r for r in readings if r.group == group]
        print()
        print(f"--- {group} ({len(matching)}) ---")
        for r in matching:
            hw = r.hardware[:30]
            name = r.name[:30]
            print(f"  [{hw:<30}] {name:<30} {_fmt_value(r):>12}")


if __name__ == "__main__":
    main()
