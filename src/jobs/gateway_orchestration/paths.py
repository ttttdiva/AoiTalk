"""AoiTalk-owned state paths, configurable for existing ledgers."""
import os
from pathlib import Path

from src.runtime_paths import HOME_ROOT

DATA_ROOT = Path(os.environ.get("AOITALK_DATA_DIR") or HOME_ROOT / "data").expanduser().resolve()
ORCHESTRATION_ROOT = DATA_ROOT / "gateway-orchestration"
DISPATCHER_DIR = Path(os.environ.get("AOITALK_WORK_DISPATCHER_DIR") or ORCHESTRATION_ROOT / "work-dispatcher").expanduser().resolve()
SUPERVISOR_DIR = Path(os.environ.get("AOITALK_WORK_SUPERVISOR_DIR") or ORCHESTRATION_ROOT / "work-supervisor").expanduser().resolve()
QUEUE_DIR = Path(os.environ.get("HOME_MCP_RESOURCE_QUEUE_DIR") or ORCHESTRATION_ROOT / "resource-queue").expanduser().resolve()
