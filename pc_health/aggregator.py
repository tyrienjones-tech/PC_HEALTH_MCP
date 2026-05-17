"""Aggregator: polls the four data-layer readers on tiered schedules, writes timestamped JSON snapshots."""

from __future__ import annotations

import argparse
import itertools
import json
import os
import time
import traceback
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from pc_health.config import EVENT_LOG_LOOKBACK_HOURS, FAST_POLL_SEC, SLOW_POLL_SEC, SNAPSHOT_DIR
from pc_health.events import _headline as _events_headline
from pc_health.events import fetch_hardware_events
from pc_health.gpu import fetch_gpus
from pc_health.sensors import fetch_sensors
from pc_health.smart import fetch_drives


def _json_default(o):
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, Path):
        return str(o)
    return str(o)


def _short_headline(headline: str) -> str:
    s = headline.removeprefix("Headline: ")
    s = s.removesuffix(" in window")
    s = s.removesuffix(" — no critical hardware events")
    return s


class Aggregator:
    """Polls live (sensors + gpu) every fast tick and slow (smart + events) every slow tick. Writes per-tier snapshots and a current.json rollup. Single-threaded, synchronous."""

    def __init__(self, snapshot_dir: Path = SNAPSHOT_DIR):
        self.snapshot_dir = snapshot_dir
        self._last_live: dict | None = None
        self._last_smart: dict | None = None
        self._last_events: dict | None = None
        self._last_slow_tick: float | None = None
        for tier in ("live", "smart", "events"):
            (snapshot_dir / tier).mkdir(parents=True, exist_ok=True)

    def capture_live(self) -> dict:
        captured_at = datetime.now().astimezone()
        start = time.monotonic()
        sensors_data: list = []
        gpus_data: list = []
        sensors_err: str | None = None
        gpus_err: str | None = None
        try:
            sensors_data = [asdict(s) for s in fetch_sensors()]
        except Exception as e:
            sensors_err = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        try:
            gpus_data = [asdict(g) for g in fetch_gpus()]
        except Exception as e:
            gpus_err = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        duration_ms = int((time.monotonic() - start) * 1000)
        snapshot = {
            "snapshot_type": "live",
            "captured_at": captured_at,
            "duration_ms": duration_ms,
            "sensors": sensors_data,
            "gpus": gpus_data,
            "errors": {"sensors": sensors_err, "gpus": gpus_err},
        }
        self._last_live = snapshot
        return snapshot

    def capture_smart(self) -> dict:
        captured_at = datetime.now().astimezone()
        start = time.monotonic()
        drives_data: list = []
        err: str | None = None
        try:
            drives_data = [asdict(d) for d in fetch_drives()]
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        duration_ms = int((time.monotonic() - start) * 1000)
        snapshot = {
            "snapshot_type": "smart",
            "captured_at": captured_at,
            "duration_ms": duration_ms,
            "drives": drives_data,
            "errors": {"smart": err},
        }
        self._last_smart = snapshot
        return snapshot

    def capture_events(self) -> dict:
        captured_at = datetime.now().astimezone()
        start = time.monotonic()
        events_data: list = []
        headline: str = ""
        err: str | None = None
        try:
            evts = fetch_hardware_events()
            events_data = [asdict(e) for e in evts]
            headline = _events_headline(evts)
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            traceback.print_exc()
        duration_ms = int((time.monotonic() - start) * 1000)
        snapshot = {
            "snapshot_type": "events",
            "captured_at": captured_at,
            "duration_ms": duration_ms,
            "lookback_hours": EVENT_LOG_LOOKBACK_HOURS,
            "events": events_data,
            "headline": headline,
            "errors": {"events": err},
        }
        self._last_events = snapshot
        return snapshot

    def write_snapshot(self, snapshot: dict) -> Path:
        snapshot_type = snapshot["snapshot_type"]
        now = datetime.now()
        day_dir = self.snapshot_dir / snapshot_type / now.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        target = day_dir / (now.strftime("%H-%M-%S") + ".json")
        self._write_atomic(target, snapshot)
        return target

    def write_current(self) -> Path:
        current = {
            "captured_at": datetime.now().astimezone(),
            "live": self._last_live,
            "smart": self._last_smart,
            "events": self._last_events,
        }
        target = self.snapshot_dir / "current.json"
        self._write_atomic(target, current)
        return target

    def run_forever(
        self,
        fast_sec: int = FAST_POLL_SEC,
        slow_sec: int = SLOW_POLL_SEC,
        skip_slow: bool = False,
    ) -> None:
        print(f"Aggregator starting (fast={fast_sec}s, slow={slow_sec}s, skip_slow={skip_slow}). Ctrl-C to stop.")
        start_mono = time.monotonic()
        try:
            for tick_index in itertools.count():
                try:
                    live = self.capture_live()
                    self.write_snapshot(live)
                    self._log_live(live)

                    if not skip_slow:
                        now_mono = time.monotonic()
                        if self._last_slow_tick is None or (now_mono - self._last_slow_tick) >= slow_sec:
                            smart = self.capture_smart()
                            self.write_snapshot(smart)
                            self._log_smart(smart)

                            events = self.capture_events()
                            self.write_snapshot(events)
                            self._log_events(events)

                            self._last_slow_tick = now_mono
                finally:
                    self.write_current()

                next_mono = start_mono + (tick_index + 1) * fast_sec
                time.sleep(max(0, next_mono - time.monotonic()))
        except KeyboardInterrupt:
            print("\nShutting down...")

    def _now_str(self) -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _log_live(self, snap: dict) -> None:
        ts = self._now_str()
        e_s, e_g = snap["errors"]["sensors"], snap["errors"]["gpus"]
        if e_s:
            print(f"{ts} [live] ERROR sensors: {e_s}", flush=True)
        if e_g:
            print(f"{ts} [live] ERROR gpus: {e_g}", flush=True)
        print(f"{ts} [live]  sensors={len(snap['sensors'])} gpus={len(snap['gpus'])} took={snap['duration_ms']}ms", flush=True)

    def _log_smart(self, snap: dict) -> None:
        ts = self._now_str()
        e = snap["errors"]["smart"]
        if e:
            print(f"{ts} [smart] ERROR: {e}", flush=True)
        print(f"{ts} [smart] drives={len(snap['drives'])} took={snap['duration_ms']}ms", flush=True)

    def _log_events(self, snap: dict) -> None:
        ts = self._now_str()
        e = snap["errors"]["events"]
        if e:
            print(f"{ts} [events] ERROR: {e}", flush=True)
        short = _short_headline(snap["headline"])
        print(f"{ts} [events] events={len(snap['events'])} headline=\"{short}\" took={snap['duration_ms']}ms", flush=True)

    def _write_atomic(self, target: Path, data: dict) -> None:
        tmp = target.with_suffix(target.suffix + ".tmp")
        content = json.dumps(data, default=_json_default, allow_nan=False, indent=2)
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)


def main() -> None:
    parser = argparse.ArgumentParser(description="PC health aggregator: tiered polling, JSON snapshots.")
    parser.add_argument("--once", action="store_true", help="Run one tick of each tier and exit.")
    parser.add_argument("--no-slow", action="store_true", help="Skip the slow tier (smart, events).")
    args = parser.parse_args()

    agg = Aggregator()

    if args.once:
        live = agg.capture_live()
        agg.write_snapshot(live)
        agg._log_live(live)
        if not args.no_slow:
            smart = agg.capture_smart()
            agg.write_snapshot(smart)
            agg._log_smart(smart)
            events = agg.capture_events()
            agg.write_snapshot(events)
            agg._log_events(events)
        agg.write_current()
    else:
        agg.run_forever(skip_slow=args.no_slow)


if __name__ == "__main__":
    main()
