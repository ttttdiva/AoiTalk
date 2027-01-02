"""AoiTalk-owned Gateway orchestration entry point."""
from pathlib import Path
import os
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.runtime_paths import HOME_ROOT
sys.path.insert(0, os.environ.get("HOME_MCP_GATEWAY_ROOT", str(HOME_ROOT.parent / "80_HomeMCPGateway")))
from src.jobs.gateway_orchestration.resource_queue_cli import main

if __name__ == "__main__":
    raise SystemExit(main())
