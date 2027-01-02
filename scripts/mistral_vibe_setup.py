"""Set up official Vibe account auth for AoiTalk. No inference or purchase."""
import argparse
import os
import subprocess
import sys
from pathlib import Path


def account_login_env(source=None):
    env = dict(os.environ if source is None else source)
    for name in list(env):
        if name.upper() in {"MISTRAL_API_KEY", "MISTRAL_FREE_API_KEY"}:
            env.pop(name)
    return env


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from src.llm.cli_backends.mistral_vibe import account_env, vibe_executable, vibe_home
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disable", action="store_true")
    args = parser.parse_args()
    home = vibe_home()
    marker = home / "aoitalk-enabled"
    if args.disable:
        marker.unlink(missing_ok=True)
        return 0
    if not Path(vibe_executable()).is_file():
        raise SystemExit("Vibe CLI not installed. Run: uv tool install mistral-vibe")
    home.mkdir(parents=True, exist_ok=True)
    scratch = home / "runtime"
    scratch.mkdir(exist_ok=True)
    print("Choose Launch browser and sign in to your Mistral subscription.")
    rc = subprocess.call([vibe_executable(), "--setup"], env=account_env(account_login_env()), cwd=scratch)
    if rc:
        return rc
    print("Confirm in Mistral Admin > Subscription that Vibe included usage is active and PAYG is OFF.")
    if input("Enable AoiTalk Vibe subscription routing? [y/N] ").strip().casefold() == "y":
        marker.touch()
        print("Enabled Vibe. Restart AoiTalk if its provider list is cached.")
    else:
        print("Vibe remains disabled for AoiTalk.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
