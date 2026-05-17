"""SMART data reader for ATA and NVMe drives via the smartctl binary."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from pc_health.config import SMARTCTL_PATH
from pc_health.thresholds import nvme_percentage_used_threshold, sata_ssd_threshold


@dataclass(frozen=True)
class DriveHealth:
    """One drive's SMART snapshot. NVMe-only fields are None on SATA and vice versa.

    Flag and derivation fields use None to mean "unevaluated" (e.g. operand missing or
    the metric is N/A for the drive type):
      A. Raw extractions: nvme_wctemp_c, nvme_cctemp_c, temperature_sensors_c, endurance_used_pct.
      B. Universal flags: temp_over_{warning,critical}, wear_{warning,critical},
         smart_status_failing, smartctl_exit_failing.
      C. NVMe-specific: spare_below_threshold + five cw_* bits decoded from critical_warning.
      D. ATA-specific: has_uncorrected_errors (attribute 187 raw > 0).

    Not hashable due to the `raw` field — wrap or strip if you need set membership."""

    device: str
    model: str
    serial: str
    firmware: str
    drive_type: str
    capacity_bytes: int | None
    smart_status_passed: bool | None
    power_on_hours: int | None
    power_cycles: int | None
    temperature_c: int | None
    data_units_read: int | None
    data_units_written: int | None
    percentage_used: int | None
    available_spare: int | None
    available_spare_threshold: int | None
    media_errors: int | None
    critical_warning: int | None
    reallocated_sectors: int | None
    pending_sectors: int | None
    offline_uncorrectable: int | None
    udma_crc_errors: int | None
    smartctl_exit_bits: int
    # A. raw-value extractions
    nvme_wctemp_c: int | None
    nvme_cctemp_c: int | None
    temperature_sensors_c: list[int | None] | None
    endurance_used_pct: int | None
    # B. universal flags
    temp_over_warning: bool | None
    temp_over_critical: bool | None
    wear_warning: bool | None
    wear_critical: bool | None
    smart_status_failing: bool | None
    smartctl_exit_failing: bool | None
    # C. NVMe-specific flags
    spare_below_threshold: bool | None
    cw_spare_below_threshold: bool | None
    cw_temp_alert: bool | None
    cw_reliability_degraded: bool | None
    cw_read_only: bool | None
    cw_volatile_backup_failed: bool | None
    # D. ATA-specific flag
    has_uncorrected_errors: bool | None
    raw: dict


_PERMISSION_HINTS = ("permission", "administrator", "denied", "elevat")


def _run_smartctl(smartctl_path: Path, args: list[str], timeout: float) -> subprocess.CompletedProcess:
    if not smartctl_path.exists():
        raise RuntimeError(f"smartctl binary not found at {smartctl_path}")
    try:
        proc = subprocess.run(
            [str(smartctl_path), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"smartctl timed out after {timeout}s on {' '.join(args)}") from e
    stderr = (proc.stderr or "").strip()
    if any(hint in stderr.lower() for hint in _PERMISSION_HINTS):
        raise RuntimeError(
            "smartctl needs admin/elevated privileges to read SMART. "
            "Re-run from an elevated PowerShell."
        )
    if proc.returncode & 0b11:
        raise RuntimeError(
            f"smartctl exit {proc.returncode} (bits {format(proc.returncode, '08b')}) "
            f"on {' '.join(args)}: {stderr or '<no stderr>'}"
        )
    return proc


def _attr_raw_by_id(table: list[dict], aid: int) -> int | None:
    for row in table:
        if row.get("id") == aid:
            return row.get("raw", {}).get("value")
    return None


def _attr_raw_by_name(table: list[dict], name: str) -> int | None:
    for row in table:
        if row.get("name") == name:
            return row.get("raw", {}).get("value")
    return None


def _parse_drive(data: dict, returncode: int) -> DriveHealth:
    device = data.get("device") or {}
    drive_type = (device.get("protocol") or "").lower()
    user_capacity = data.get("user_capacity") or {}
    smart_status = data.get("smart_status") or {}
    power_on_time = data.get("power_on_time") or {}
    temperature = data.get("temperature") or {}
    nvme_log = data.get("nvme_smart_health_information_log") or {}
    table = (data.get("ata_smart_attributes") or {}).get("table") or []
    endurance_used_block = data.get("endurance_used") or {}

    is_nvme = drive_type == "nvme"
    is_ata = drive_type == "ata"

    if is_nvme:
        data_units_read = nvme_log.get("data_units_read")
        data_units_written = nvme_log.get("data_units_written")
    elif is_ata:
        data_units_read = _attr_raw_by_name(table, "Total_LBAs_Read")
        data_units_written = _attr_raw_by_name(table, "Total_LBAs_Written")
    else:
        data_units_read = None
        data_units_written = None

    temperature_c = temperature.get("current")
    smart_status_passed = smart_status.get("passed")
    critical_warning = nvme_log.get("critical_warning") if is_nvme else None
    available_spare = nvme_log.get("available_spare") if is_nvme else None
    available_spare_threshold = nvme_log.get("available_spare_threshold") if is_nvme else None

    # A. raw-value extractions
    nvme_wctemp_c = temperature.get("op_limit_max") if is_nvme else None
    nvme_cctemp_c = temperature.get("critical_limit_max") if is_nvme else None
    temperature_sensors_c = nvme_log.get("temperature_sensors") if is_nvme else None
    endurance_used_pct = endurance_used_block.get("current_percent")
    if endurance_used_pct is None and is_nvme:
        endurance_used_pct = nvme_log.get("percentage_used")

    # B. universal flags
    if is_nvme:
        temp_warn_thr, temp_crit_thr = nvme_wctemp_c, nvme_cctemp_c
    elif is_ata:
        sata_thr = sata_ssd_threshold()
        temp_warn_thr, temp_crit_thr = sata_thr["warning_c"], sata_thr["critical_c"]
    else:
        temp_warn_thr, temp_crit_thr = None, None

    temp_over_warning = (
        temperature_c >= temp_warn_thr
        if (temperature_c is not None and temp_warn_thr is not None)
        else None
    )
    temp_over_critical = (
        temperature_c >= temp_crit_thr
        if (temperature_c is not None and temp_crit_thr is not None)
        else None
    )

    wear_thr = nvme_percentage_used_threshold()
    wear_warning = (
        endurance_used_pct >= wear_thr["warning_pct"]
        if endurance_used_pct is not None
        else None
    )
    wear_critical = (
        endurance_used_pct >= wear_thr["critical_pct"]
        if endurance_used_pct is not None
        else None
    )

    smart_status_failing = (not smart_status_passed) if smart_status_passed is not None else None
    smartctl_exit_failing = bool(returncode & 0b00001000)

    # C. NVMe-specific flags
    if is_nvme:
        spare_below_threshold = (
            available_spare < available_spare_threshold
            if (available_spare is not None and available_spare_threshold is not None)
            else None
        )
        if critical_warning is not None:
            cw_spare_below_threshold = bool(critical_warning & 0b00000001)
            cw_temp_alert = bool(critical_warning & 0b00000010)
            cw_reliability_degraded = bool(critical_warning & 0b00000100)
            cw_read_only = bool(critical_warning & 0b00001000)
            cw_volatile_backup_failed = bool(critical_warning & 0b00010000)
        else:
            cw_spare_below_threshold = None
            cw_temp_alert = None
            cw_reliability_degraded = None
            cw_read_only = None
            cw_volatile_backup_failed = None
    else:
        spare_below_threshold = None
        cw_spare_below_threshold = None
        cw_temp_alert = None
        cw_reliability_degraded = None
        cw_read_only = None
        cw_volatile_backup_failed = None

    # D. ATA-specific flag
    if is_ata:
        ata_187 = _attr_raw_by_id(table, 187)
        has_uncorrected_errors = (ata_187 > 0) if ata_187 is not None else None
    else:
        has_uncorrected_errors = None

    return DriveHealth(
        device=device.get("name", ""),
        model=data.get("model_name", ""),
        serial=data.get("serial_number", ""),
        firmware=data.get("firmware_version", ""),
        drive_type=drive_type,
        capacity_bytes=user_capacity.get("bytes"),
        smart_status_passed=smart_status_passed,
        power_on_hours=power_on_time.get("hours"),
        power_cycles=data.get("power_cycle_count"),
        temperature_c=temperature_c,
        data_units_read=data_units_read,
        data_units_written=data_units_written,
        percentage_used=nvme_log.get("percentage_used") if is_nvme else None,
        available_spare=available_spare,
        available_spare_threshold=available_spare_threshold,
        media_errors=nvme_log.get("media_errors") if is_nvme else None,
        critical_warning=critical_warning,
        reallocated_sectors=_attr_raw_by_id(table, 5) if is_ata else None,
        pending_sectors=_attr_raw_by_id(table, 197) if is_ata else None,
        offline_uncorrectable=_attr_raw_by_id(table, 198) if is_ata else None,
        udma_crc_errors=_attr_raw_by_id(table, 199) if is_ata else None,
        smartctl_exit_bits=returncode,
        nvme_wctemp_c=nvme_wctemp_c,
        nvme_cctemp_c=nvme_cctemp_c,
        temperature_sensors_c=temperature_sensors_c,
        endurance_used_pct=endurance_used_pct,
        temp_over_warning=temp_over_warning,
        temp_over_critical=temp_over_critical,
        wear_warning=wear_warning,
        wear_critical=wear_critical,
        smart_status_failing=smart_status_failing,
        smartctl_exit_failing=smartctl_exit_failing,
        spare_below_threshold=spare_below_threshold,
        cw_spare_below_threshold=cw_spare_below_threshold,
        cw_temp_alert=cw_temp_alert,
        cw_reliability_degraded=cw_reliability_degraded,
        cw_read_only=cw_read_only,
        cw_volatile_backup_failed=cw_volatile_backup_failed,
        has_uncorrected_errors=has_uncorrected_errors,
        raw=data,
    )


def scan_devices(smartctl_path: Path = SMARTCTL_PATH, timeout: float = 15.0) -> list[str]:
    proc = _run_smartctl(smartctl_path, ["--scan-open", "-j"], timeout)
    return [d.get("name", "") for d in json.loads(proc.stdout).get("devices", [])]


def query_device(device: str, smartctl_path: Path = SMARTCTL_PATH, timeout: float = 30.0) -> DriveHealth:
    proc = _run_smartctl(smartctl_path, ["-j", "-x", device], timeout)
    return _parse_drive(json.loads(proc.stdout), proc.returncode)


def fetch_drives(smartctl_path: Path = SMARTCTL_PATH) -> list[DriveHealth]:
    return [query_device(d, smartctl_path=smartctl_path) for d in scan_devices(smartctl_path)]


def _na(value, suffix: str = "") -> str:
    return "N/A" if value is None else f"{value}{suffix}"


def _fmt_hours(hours: int | None) -> str:
    if hours is None:
        return "N/A"
    days = hours // 24
    if days < 365:
        return f"{hours} hours ({days} days)"
    years = hours / 24 / 365.25
    return f"{hours} hours (~{years:.1f} years)"


def _fmt_nvme_data(units: int | None) -> str:
    if units is None:
        return "N/A"
    return f"{round(units * 1000 * 512 / 1024**3)} GB"


def _print_drive(d: DriveHealth) -> None:
    if d.capacity_bytes is None:
        header_tail = d.drive_type
    else:
        header_tail = f"{d.drive_type}, {d.capacity_bytes / 1e9:.1f} GB"
    print(f"{d.device}  {d.model}  ({header_tail})")

    if d.smart_status_passed is True:
        smart_str = "PASSED"
    elif d.smart_status_passed is False:
        smart_str = "FAILED"
    else:
        smart_str = "N/A"
    print(f"  SMART       : {smart_str}")
    print(f"  Power-on    : {_fmt_hours(d.power_on_hours)}")
    print(f"  Power cycles: {_na(d.power_cycles)}")
    print(f"  Temperature : {_na(d.temperature_c, ' °C')}")

    if d.drive_type == "nvme":
        print(f"  Data read   : {_fmt_nvme_data(d.data_units_read)}")
        print(f"  Data written: {_fmt_nvme_data(d.data_units_written)}")
        print(
            f"  Wear        : {_na(d.percentage_used, '%')} used, "
            f"{_na(d.available_spare, '%')} spare available "
            f"(threshold {_na(d.available_spare_threshold, '%')})"
        )
        print(f"  Critical warnings: {_na(d.critical_warning)}")
        print(f"  Media errors: {_na(d.media_errors)}")
    elif d.drive_type == "ata":
        print(f"  Reallocated sectors    : {_na(d.reallocated_sectors)}")
        print(f"  Pending sectors        : {_na(d.pending_sectors)}")
        print(f"  Offline uncorrectable  : {_na(d.offline_uncorrectable)}")
        print(f"  UDMA CRC errors        : {_na(d.udma_crc_errors)}")


def main() -> None:
    drives = fetch_drives()
    for i, d in enumerate(drives):
        if i > 0:
            print()
        _print_drive(d)


if __name__ == "__main__":
    main()
