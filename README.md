# PC_HEALTH

A local, read-only longevity monitor for Windows PCs. PC_HEALTH polls LibreHardwareMonitor, `smartctl`, `nvidia-smi`, and the Windows Event Log on a tiered schedule, aggregates the readings into timestamped JSON snapshots on disk, and optionally exposes them to AI clients via a Model Context Protocol (MCP) server. The goal is to make hardware health legible — to you, or to an agent reasoning on your behalf — over time, without sending anything off the machine.

## What it is — and what it isn't

- **Local-only.** Everything runs on your machine. No telemetry, no network calls except to `http://localhost:8085` (LibreHardwareMonitor). Nothing is uploaded.
- **Read-only by design.** PC_HEALTH does not change fan curves, power limits, voltages, clocks, or BIOS settings. It does not trigger SMART self-tests. It does not write to firmware. It only observes.
- **Snapshot-based.** Readings are written as JSON files under `snapshots/`. You can grep, parse, plot, or feed them to anything.
- **AI integration is opt-in.** Without the MCP server, this is just a passive snapshot collector you query yourself. With it, an MCP-aware client (Claude Code, Claude Desktop, etc.) can read the snapshots through five well-defined tools.

## Requirements

- Windows 10 or 11.
- Python 3.11 or newer (`tomllib` is required, which is stdlib from 3.11).
- [**LibreHardwareMonitor**](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor) with its built-in web server enabled. Defaults to `http://localhost:8085/data.json`.
- [**smartmontools**](https://www.smartmontools.org/) 7.5 or newer, providing `smartctl.exe`. Run elevated when you query SMART — `smartctl` needs admin rights on Windows.
- **NVIDIA driver** providing `nvidia-smi` on `PATH`, if you have an NVIDIA GPU. Not required otherwise — the GPU reader returns an empty list when `nvidia-smi` is absent.

## Setup

1. **Install LibreHardwareMonitor.** Open it, go to *Options → Remote Web Server*, set the port to `8085`, and check *Run*. Confirm `http://localhost:8085/data.json` returns JSON in a browser.
2. **Install [smartmontools](https://www.smartmontools.org/).** Then make `smartctl.exe` discoverable in one of two ways — pick whichever fits your habits:
   - **(a) Put it on `PATH`.** Add the smartmontools `bin\` directory to your `PATH` environment variable.
   - **(b) Set `PCHEALTH_SMARTCTL`** to the full path of `smartctl.exe`, e.g. in PowerShell:
     ```powershell
     $env:PCHEALTH_SMARTCTL = "C:\Program Files\smartmontools\bin\smartctl.exe"
     ```
     Either form is picked up at runtime. The env var takes precedence over `PATH`.
3. **Clone this repo** and create a virtual environment:
   ```powershell
   git clone <your-fork-url> PC_HEALTH
   cd PC_HEALTH
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -e .
   ```
4. **(Optional) Review `pc_health/config.py`.** It defines a handful of paths and polling cadences. The defaults work out of the box for the standard repo layout; adjust if you want non-default behavior:
   - `LHM_URL` — change if LibreHardwareMonitor uses a different port.
   - `SNAPSHOT_DIR` / `APP_DIR` — where snapshots are written. The defaults point to `<repo_root>/snapshots`; edit if you want snapshots elsewhere.
   - `FAST_POLL_SEC`, `SLOW_POLL_SEC`, `EVENT_LOG_LOOKBACK_HOURS` — polling cadences (defaults: 60 s live, 1 h SMART/events, 24 h event-log window).
   - `smartctl` is resolved automatically — see step 2; you don't edit it here.
5. **(Optional) Customize `pc_health/thresholds.toml`.** Per-CPU temperature warning/critical cutoffs, SATA SSD temp limits, and NVMe wear (`percentage_used`) limits live here. The file ships with sensible defaults and an example per-model override; you can add more `[[cpu_package_temp.by_model]]` entries to match your hardware.
6. **Run the aggregator from an elevated PowerShell** (admin is required for `smartctl`):
   ```powershell
   python -m pc_health.aggregator
   ```
   This polls forever, writing snapshots into `snapshots/live/<date>/`, `snapshots/smart/<date>/`, and `snapshots/events/<date>/`, plus a continuously-overwritten `snapshots/current.json` rollup. Use `--once` for a single capture, or `--no-slow` to skip SMART and event polling for a faster live-only loop.

You can also run the individual readers directly to print human-readable output:

```powershell
python -m pc_health.sensors    # LibreHardwareMonitor readings
python -m pc_health.smart      # SMART per drive (needs admin)
python -m pc_health.gpu        # nvidia-smi per GPU
python -m pc_health.events     # hardware-relevant Windows events
```

## AI integration (optional)

PC_HEALTH ships an MCP server that exposes the snapshot directory to MCP-aware clients. MCP ([Model Context Protocol](https://modelcontextprotocol.io/)) is a JSON-RPC protocol that lets agents call typed tools — in this case, five read-only tools that surface the snapshot data.

### The tools

- **`get_current_health`** — single-call snapshot of all three tiers (live, SMART, events) plus per-tier freshness annotation. The default call.
- **`get_recent_live`** — live snapshots within the last N minutes, for trend reasoning.
- **`get_smart_history`** — per-drive SMART history across N days, sampled evenly.
- **`get_recent_events`** — Windows Event Log hardware events within N hours.
- **`list_drives`** — drive list with stable IDs, used to resolve human references like "the SATA drive" to a canonical id for `get_smart_history`.

### Wiring it up

**Claude Code** (CLI):

```bash
claude mcp add pc-health -- python -m mcp_server
```

The command should be runnable from the repo root with the venv active.

**Claude Desktop**: add an entry to your `claude_desktop_config.json` MCP servers map, for example:

```json
{
  "mcpServers": {
    "pc-health": {
      "command": "python",
      "args": ["-m", "mcp_server"],
      "cwd": "C:\\path\\to\\PC_HEALTH"
    }
  }
}
```

Adjust `command` to point at your venv's Python if you don't want to rely on `PATH`.

The MCP server is pure stdio — it reads only `snapshots/current.json` and the per-tier history directories. It does not poll hardware itself; the aggregator must be running (or have run recently enough) for the freshness flags to read `fresh`.

## Architecture

PC_HEALTH is a small, deliberately straightforward pipeline.

**Readers.** Four modules in `pc_health/` each wrap one source: `sensors.py` talks to LibreHardwareMonitor's HTTP JSON tree and flattens it to `SensorReading` rows; `smart.py` shells out to `smartctl -j -x` and parses NVMe and ATA fields into a single `DriveHealth` dataclass; `gpu.py` parses two `nvidia-smi` invocations (CSV `--query-gpu` for live values, text-mode `-q -d TEMPERATURE` for thermal limits) into `GpuHealth`; `events.py` runs `Get-WinEvent` via PowerShell and categorizes hardware-relevant entries.

**Aggregator.** `pc_health/aggregator.py` is a single-threaded loop with two cadences — a fast tick that captures live sensors and GPU state every `FAST_POLL_SEC`, and a slow tick that captures SMART and event-log state every `SLOW_POLL_SEC`. Each tier is written as its own timestamped JSON file under `snapshots/<tier>/<YYYY-MM-DD>/<HH-MM-SS>.json`, and a `current.json` rollup is rewritten atomically every fast tick. Failures in any reader are caught, logged, and recorded in the snapshot's `errors` field — the loop keeps running.

**MCP server.** `mcp_server/server.py` defines the five tools as thin readers over the snapshot directory. `mcp_server/snapshots.py` carries the directory-walking, even-sampling, and freshness helpers. The server has no awareness of the readers and no live polling capability — it is strictly a view onto what the aggregator has already written.

**Thresholds.** Per design, PC_HEALTH consumes thresholds in-band wherever the source provides them. NVMe `WCTEMP` / `CCTEMP` come from the `nvme_smart_health_information_log` block; GPU slowdown and shutdown temps come from `nvidia-smi -q -d TEMPERATURE`; ATA pre-fail attribute `THRESH` values come from `ata_smart_attributes.table`. `thresholds.toml` carries only the small set of cutoffs that have no in-band source — CPU package temperature, SATA SSD temperature, and NVMe wear percentage — and it supports a per-CPU-model override table indexed by substring match against the reported CPU name.

## License

MIT — see [LICENSE](LICENSE).
