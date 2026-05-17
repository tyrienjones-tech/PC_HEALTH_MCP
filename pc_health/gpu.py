"""NVIDIA GPU telemetry reader: wraps `nvidia-smi --query-gpu=...` CSV output."""

from __future__ import annotations

import csv
import re
import subprocess
from dataclasses import dataclass

from pc_health.config import NVIDIA_SMI


_QUERY_FIELDS = [
    "name",
    "uuid",
    "driver_version",
    "temperature.gpu",
    "temperature.memory",
    "power.draw",
    "power.limit",
    "clocks.gr",
    "clocks.mem",
    "clocks.sm",
    "clocks.video",
    "utilization.gpu",
    "utilization.memory",
    "memory.used",
    "memory.total",
    "memory.free",
    "fan.speed",
    "pstate",
    "clocks_throttle_reasons.active",
    "clocks_throttle_reasons.gpu_idle",
    "clocks_throttle_reasons.applications_clocks_setting",
    "clocks_throttle_reasons.sw_power_cap",
    "clocks_throttle_reasons.hw_slowdown",
    "clocks_throttle_reasons.hw_thermal_slowdown",
    "clocks_throttle_reasons.hw_power_brake_slowdown",
    "clocks_throttle_reasons.sw_thermal_slowdown",
    "clocks_throttle_reasons.sync_boost",
    "ecc.errors.corrected.aggregate.total",
    "ecc.errors.uncorrected.aggregate.total",
    "pcie.link.gen.current",
    "pcie.link.width.current",
]

_NA_TOKENS = ("[N/A]", "[Not Supported]", "[Insufficient Permissions]", "")


@dataclass(frozen=True)
class GpuHealth:
    """One NVIDIA GPU's telemetry snapshot. None marks [N/A] / unsupported by the GPU.

    The thermal-limit fields (slowdown/shutdown/max_op/target) come from
    `nvidia-smi -q -d TEMPERATURE` (the CSV `tlimit.*` siblings don't exist on consumer
    cards). They are None if the card doesn't report that limit. The `temp_over_*`
    flag fields are None when either operand is unavailable; True/False otherwise via
    >= comparison.

    Not hashable due to the `raw` field — wrap or strip if you need set membership."""

    name: str
    uuid: str
    driver_version: str
    temperature_c: int | None
    memory_temperature_c: int | None
    power_draw_w: float | None
    power_limit_w: float | None
    clock_graphics_mhz: int | None
    clock_memory_mhz: int | None
    clock_sm_mhz: int | None
    clock_video_mhz: int | None
    utilization_gpu_pct: int | None
    utilization_memory_pct: int | None
    memory_used_mb: int | None
    memory_total_mb: int | None
    memory_free_mb: int | None
    fan_speed_pct: int | None
    pstate: str | None
    throttle_active: bool | None
    throttle_gpu_idle: bool | None
    throttle_applications_clocks: bool | None
    throttle_sw_power_cap: bool | None
    throttle_hw_slowdown: bool | None
    throttle_hw_thermal: bool | None
    throttle_hw_power_brake: bool | None
    throttle_sw_thermal: bool | None
    throttle_sync_boost: bool | None
    ecc_errors_corrected_total: int | None
    ecc_errors_uncorrected_total: int | None
    pcie_gen_current: int | None
    pcie_width_current: int | None
    slowdown_temp_c: int | None
    shutdown_temp_c: int | None
    max_op_temp_c: int | None
    target_temp_c: int | None
    temp_over_target: bool | None
    temp_over_slowdown: bool | None
    raw: dict


def _to_int(s: str) -> int | None:
    if s in _NA_TOKENS:
        return None
    try:
        return int(s)
    except ValueError:
        return None


def _to_float(s: str) -> float | None:
    if s in _NA_TOKENS:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _to_str(s: str) -> str | None:
    if s in _NA_TOKENS:
        return None
    return s


def _to_throttle(s: str) -> bool | None:
    if s == "Active":
        return True
    if s == "Not Active":
        return False
    if s.startswith(("0x", "0X")):
        try:
            return int(s, 16) != 0
        except ValueError:
            return None
    return None


_GPU_SECTION_HEADER = re.compile(r"^GPU [0-9A-Fa-f:.]+$")
_THERMAL_LIMIT_PATTERNS = [
    (re.compile(r"^\s+GPU Shutdown Temp\s*:\s*(\S+)"), "shutdown_temp_c"),
    (re.compile(r"^\s+GPU Slowdown Temp\s*:\s*(\S+)"), "slowdown_temp_c"),
    (re.compile(r"^\s+GPU Max Operating Temp\s*:\s*(\S+)"), "max_op_temp_c"),
    (re.compile(r"^\s+GPU Target Temperature\s*:\s*(\S+)"), "target_temp_c"),
]


def _fetch_thermal_limits(nvidia_smi: str = NVIDIA_SMI, timeout: float = 5.0) -> list[dict[str, int | None]]:
    """Parse `nvidia-smi -q -d TEMPERATURE`. Returns one dict per attached GPU in section order (matches --query-gpu ordering on this platform). Each dict has keys: shutdown_temp_c, slowdown_temp_c, max_op_temp_c, target_temp_c. Values are int or None — None means the card reported 'N/A' or the label wasn't found (format drift). Returns [] on subprocess failure."""
    try:
        proc = subprocess.run(
            [nvidia_smi, "-q", "-d", "TEMPERATURE"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []

    sections: list[list[str]] = []
    current: list[str] | None = None
    for line in proc.stdout.splitlines():
        if _GPU_SECTION_HEADER.match(line.strip()):
            current = []
            sections.append(current)
        elif current is not None:
            current.append(line)

    results: list[dict[str, int | None]] = []
    for section in sections:
        limits: dict[str, int | None] = {}
        for line in section:
            for pattern, key in _THERMAL_LIMIT_PATTERNS:
                m = pattern.match(line)
                if not m:
                    continue
                val = m.group(1)
                if val == "N/A":
                    limits[key] = None
                else:
                    try:
                        limits[key] = int(val)
                    except ValueError:
                        limits[key] = None
                break
        results.append(limits)

    return results


def _parse_row(cells: list[str], limits: dict[str, int | None] | None = None) -> GpuHealth:
    cells = [c.strip() for c in cells]
    raw = dict(zip(_QUERY_FIELDS, cells))
    temperature_c = _to_int(cells[3])

    limits = limits or {}
    slowdown = limits.get("slowdown_temp_c")
    shutdown = limits.get("shutdown_temp_c")
    max_op = limits.get("max_op_temp_c")
    target = limits.get("target_temp_c")

    temp_over_target = (
        temperature_c >= target
        if (temperature_c is not None and target is not None)
        else None
    )
    temp_over_slowdown = (
        temperature_c >= slowdown
        if (temperature_c is not None and slowdown is not None)
        else None
    )

    return GpuHealth(
        name=cells[0],
        uuid=cells[1],
        driver_version=cells[2],
        temperature_c=temperature_c,
        memory_temperature_c=_to_int(cells[4]),
        power_draw_w=_to_float(cells[5]),
        power_limit_w=_to_float(cells[6]),
        clock_graphics_mhz=_to_int(cells[7]),
        clock_memory_mhz=_to_int(cells[8]),
        clock_sm_mhz=_to_int(cells[9]),
        clock_video_mhz=_to_int(cells[10]),
        utilization_gpu_pct=_to_int(cells[11]),
        utilization_memory_pct=_to_int(cells[12]),
        memory_used_mb=_to_int(cells[13]),
        memory_total_mb=_to_int(cells[14]),
        memory_free_mb=_to_int(cells[15]),
        fan_speed_pct=_to_int(cells[16]),
        pstate=_to_str(cells[17]),
        throttle_active=_to_throttle(cells[18]),
        throttle_gpu_idle=_to_throttle(cells[19]),
        throttle_applications_clocks=_to_throttle(cells[20]),
        throttle_sw_power_cap=_to_throttle(cells[21]),
        throttle_hw_slowdown=_to_throttle(cells[22]),
        throttle_hw_thermal=_to_throttle(cells[23]),
        throttle_hw_power_brake=_to_throttle(cells[24]),
        throttle_sw_thermal=_to_throttle(cells[25]),
        throttle_sync_boost=_to_throttle(cells[26]),
        ecc_errors_corrected_total=_to_int(cells[27]),
        ecc_errors_uncorrected_total=_to_int(cells[28]),
        pcie_gen_current=_to_int(cells[29]),
        pcie_width_current=_to_int(cells[30]),
        slowdown_temp_c=slowdown,
        shutdown_temp_c=shutdown,
        max_op_temp_c=max_op,
        target_temp_c=target,
        temp_over_target=temp_over_target,
        temp_over_slowdown=temp_over_slowdown,
        raw=raw,
    )


def fetch_gpus(nvidia_smi: str = NVIDIA_SMI, timeout: float = 5.0) -> list[GpuHealth]:
    query = ",".join(_QUERY_FIELDS)
    try:
        proc = subprocess.run(
            [nvidia_smi, f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as e:
        raise RuntimeError(
            f"nvidia-smi not found at {nvidia_smi!r}. "
            f"Confirm NVIDIA driver is installed and nvidia-smi is on PATH."
        ) from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"nvidia-smi timed out after {timeout}s") from e

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        if "No devices were found" in stderr:
            return []
        raise RuntimeError(f"nvidia-smi failed (exit {proc.returncode}): {stderr or '<no stderr>'}")

    reader = csv.reader(proc.stdout.splitlines())
    rows = [row for row in reader if row]

    limits = _fetch_thermal_limits(nvidia_smi=nvidia_smi, timeout=timeout)

    return [
        _parse_row(row, limits[i] if i < len(limits) else None)
        for i, row in enumerate(rows)
    ]


_SERIOUS_THROTTLES = [
    ("HW_SLOWDOWN", "throttle_hw_slowdown"),
    ("HW_THERMAL", "throttle_hw_thermal"),
    ("HW_POWER_BRAKE", "throttle_hw_power_brake"),
    ("SW_THERMAL", "throttle_sw_thermal"),
]


def _na(value, suffix: str = "") -> str:
    return "N/A" if value is None else f"{value}{suffix}"


def _na_float(value, suffix: str = "") -> str:
    return "N/A" if value is None else f"{value:.1f}{suffix}"


def _throttle_line(g: GpuHealth) -> str:
    active = [name for name, attr in _SERIOUS_THROTTLES if getattr(g, attr) is True]
    if active:
        return f"  Throttling : [!] {', '.join(active)} active"
    return "  Throttling : none active"


def _ecc_line(g: GpuHealth) -> str:
    c = g.ecc_errors_corrected_total
    u = g.ecc_errors_uncorrected_total
    if c is None and u is None:
        return "  ECC        : N/A (consumer card)"
    return f"  ECC        : {_na(c)} corrected, {_na(u)} uncorrected"


def _print_gpu(g: GpuHealth) -> None:
    pstate = g.pstate if g.pstate else "N/A"
    print(f"{g.name}  (driver {g.driver_version}, {pstate})")

    temp_str = _na(g.temperature_c, " °C")
    mem_temp_str = _na(g.memory_temperature_c, " °C")
    print(f"  Temperature: {temp_str:<13}(memory: {mem_temp_str})")

    print(f"  Power      : {_na_float(g.power_draw_w, ' W')} / {_na_float(g.power_limit_w, ' W')}")

    print(
        f"  Clocks     : graphics {_na(g.clock_graphics_mhz, ' MHz')}, "
        f"memory {_na(g.clock_memory_mhz, ' MHz')}, "
        f"SM {_na(g.clock_sm_mhz, ' MHz')}, "
        f"video {_na(g.clock_video_mhz, ' MHz')}"
    )

    print(
        f"  Utilization: GPU {_na(g.utilization_gpu_pct, ' %')}, "
        f"memory {_na(g.utilization_memory_pct, ' %')}"
    )

    print(
        f"  Memory     : {_na(g.memory_used_mb)} / {_na(g.memory_total_mb)} MB used "
        f"({_na(g.memory_free_mb)} MB free)"
    )

    print(f"  Fan        : {_na(g.fan_speed_pct, ' %')}")

    pcie = f"Gen {_na(g.pcie_gen_current)} x{_na(g.pcie_width_current)}"
    print(f"  PCIe       : {pcie}")

    print(_throttle_line(g))
    print(_ecc_line(g))


def main() -> None:
    gpus = fetch_gpus()
    if not gpus:
        print("No NVIDIA devices were found.")
        return
    for i, g in enumerate(gpus):
        if i > 0:
            print()
        _print_gpu(g)


if __name__ == "__main__":
    main()
