"""Gateway worker with AoiTalk dispatcher admission guard."""
from pathlib import Path
import sys


def main(argv):
    if len(argv) != 3 or argv[0] != "--gateway-root":
        raise SystemExit(2)
    gateway_root = Path(argv[1])
    if not gateway_root.is_absolute():
        raise SystemExit(2)
    gateway_root = gateway_root.resolve(strict=True)
    if not (gateway_root / "home_mcp_gateway" / "job_worker.py").is_file():
        raise SystemExit(2)
    directory = Path(argv[2])
    if not directory.is_absolute():
        raise SystemExit(2)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.path.insert(0, str(gateway_root))
    from home_mcp_gateway.job_worker import run_with_worker_log
    from src.jobs.gateway_orchestration.guard import DispatcherGuard
    return run_with_worker_log(directory, guard=DispatcherGuard())


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
