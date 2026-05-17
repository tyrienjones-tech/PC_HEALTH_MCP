from __future__ import annotations

import os
import shutil
from pathlib import Path

# In the public layout, the repo root IS the app root.
# config.py lives at <repo_root>/pc_health/config.py → two .parent hops.
PROJECT_ROOT = Path(__file__).parent.parent
APP_DIR = PROJECT_ROOT  # alias preserved for backward-compatible imports

# LibreHardwareMonitor — local web server on port 8085.
LHM_URL = "http://localhost:8085/data.json"
LHM_TIMEOUT_SEC = 5.0

# smartctl resolution order:
#   1. PCHEALTH_SMARTCTL environment variable (full path to .exe)
#   2. shutil.which("smartctl") — pick up from PATH
#   3. bare "smartctl" — works if on PATH at runtime
SMARTCTL_PATH = Path(
    os.environ.get("PCHEALTH_SMARTCTL")
    or shutil.which("smartctl")
    or "smartctl"
)

NVIDIA_SMI = "nvidia-smi"
SNAPSHOT_DIR = APP_DIR / "snapshots"

FAST_POLL_SEC = 60
SLOW_POLL_SEC = 3600
EVENT_LOG_LOOKBACK_HOURS = 24
