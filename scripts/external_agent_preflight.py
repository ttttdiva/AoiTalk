"""Read-only account/app preflight for the external AoiDots worker adapters."""
import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.services.cue_transport import CueTransport
from src.services.remote_agent_channel import RemoteAgentError
from src.services.pickle_transport import PickleTransport, pickle_target


async def main():
    from dotenv import load_dotenv
    from src.runtime_paths import HOME_ROOT
    load_dotenv(HOME_ROOT / ".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("provider", choices=("cue", "pickle"))
    args = parser.parse_args()
    try:
        if args.provider == "cue":
            key = os.getenv("MANUS_API_KEY")
            if not key:
                raise SystemExit("MANUS_API_KEY is not set")
            for agent in await CueTransport(key).agents():
                print(agent.get("nickname", ""), agent.get("task_id", ""))
        else:
            target = pickle_target()
            if not target:
                raise SystemExit("Run scripts/setup_pickle_sheets.py connect first")
            transport = PickleTransport(target)
            async with transport.session(time.monotonic() + 150):
                await asyncio.to_thread(transport.preflight)
            print("Pickle Sheets queue is readable (no message sent)")
    except RemoteAgentError as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    asyncio.run(main())
