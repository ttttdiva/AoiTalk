"""Sign a fixed AoiTalk build with the protected release key.

Every supported device (API 28+) verifies APK Signature Scheme v3.
Credential provisioning never runs inside a build.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys

if __package__:
    from . import mobile_release_manifest as manifest, mobile_signing_identity as vault
else:
    import mobile_release_manifest as manifest
    import mobile_signing_identity as vault

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def _workspace(scratch: Path):
    vault.check_directory(scratch)
    directory = scratch / ("android-sign-" + secrets.token_hex(16))
    vault.private_directory(directory)
    try:
        yield directory
    finally:
        for file in directory.iterdir():
            if file.is_file() and not file.is_symlink():
                file.unlink()
        directory.rmdir()


def _run(directory: Path, command: list[str], passwords: tuple[bytes, ...] = ()) -> str:
    # Signer passwords are supplied only through an inherited anonymous pipe.
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper()
        in {"PATH", "WINDIR", "SYSTEMROOT", "USERPROFILE", "LOCALAPPDATA", "JAVA_HOME"}
    }
    env.update(TEMP=str(directory), TMP=str(directory), TMPDIR=str(directory))
    if any(b"\n" in p or b"\r" in p or not p for p in passwords):
        raise ValueError("Invalid signer input")
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        timeout=180,
        check=False,
        input=b"".join(password + b"\n" for password in passwords),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        # Do not include provider stderr, input paths or source values.
        raise RuntimeError(f"Android signing tool failed (exit {result.returncode})")
    return result.stdout.decode("utf-8", errors="replace")


def _tool(directory: Path, args: list[str], passwords: tuple[bytes, ...] = ()) -> str:
    java = Path(os.environ["JAVA_HOME"]) / "bin" / "java.exe"
    jar = (
        Path(manifest.android_tool("build-tools", "apksigner.bat")).parent
        / "lib"
        / "apksigner.jar"
    )
    if (
        not java.is_file()
        or not jar.is_file()
        or not java.is_absolute()
        or not jar.is_absolute()
    ):
        raise ValueError("Java or APK signer missing")
    return _run(
        directory,
        [
            str(java),
            "-XX:-UsePerfData",
            "-Djava.io.tmpdir=" + str(directory),
            "-Duser.language=en",
            "-Duser.country=US",
            "-jar",
            str(jar),
            *args,
        ],
        passwords,
    )


def _validate_input(unsigned: Path, output: Path, release: dict, scratch: Path) -> None:
    source = ROOT / "apps/mobile/app/build/outputs/apk/release/app-release-unsigned.apk"
    expected = (
        ROOT
        / "artifacts/releases/mobile"
        / ("v" + release["versionName"])
        / "aoitalk-mobile.apk"
    )
    if unsigned != source or output != expected:
        raise ValueError("Unrecognized signing paths")
    for path in (source.parent, output.parent, scratch):
        vault.check_directory(path)
    launch = Path(os.environ["AOITALK_RELEASE_LAUNCH_ROOT"])
    vault.check_directory(launch)
    if not scratch.is_relative_to(launch / "temp") or not ROOT.is_relative_to(
        launch / "temp"
    ):
        raise ValueError("Signing requires an isolated build checkout")
    meta = source.lstat()
    if (
        not stat.S_ISREG(meta.st_mode)
        or meta.st_file_attributes & 0x400
        or meta.st_nlink != 1
    ):
        raise ValueError("Invalid release input")
    if os.path.lexists(output):
        raise FileExistsError("Refusing to overwrite a signed build")


def _checked_copy(unsigned: Path, snapshot: Path, sha256: str) -> None:
    """Consume exactly the bytes inspected by the pre-signing gate."""
    if not re.fullmatch(r"[a-fA-F0-9]{64}", sha256):
        raise ValueError("Invalid input digest")
    digest = hashlib.sha256()
    with unsigned.open("rb") as src, snapshot.open("xb") as dest:
        while block := src.read(1024 * 1024):
            digest.update(block)
            dest.write(block)
    if not hmac.compare_digest(digest.hexdigest(), sha256.lower()):
        raise ValueError("Unsigned input changed")


def sign(unsigned: Path, output: Path, sha256: str) -> None:
    release = manifest.release_identity(ROOT)
    scratch = Path(os.environ["TEMP"])
    _validate_input(unsigned, output, release, scratch)
    with _workspace(scratch) as directory:
        snapshot = directory / "input.apk"
        # Pin the actual input used by the signer, not an unchecked second open.
        _checked_copy(unsigned, snapshot, sha256)
        badging = _run(
            directory,
            [
                manifest.android_tool("build-tools", "aapt2.exe"),
                "dump",
                "badging",
                str(snapshot),
            ],
        )
        primary = re.search(
            r"^package: name='([^']+)' versionCode='(\d+)' versionName='([^']+)'",
            badging,
            re.M,
        )
        if (
            primary is None
            or primary.groups()
            != (
                release["applicationId"],
                str(release["versionCode"]),
                release["versionName"],
            )
            or "application-debuggable" in badging
            or re.findall(r"^(?:minSdkVersion|sdkVersion):'(\d+)'\s*$", badging, re.M) != ["28"]
        ):
            raise ValueError("APK application identity mismatch")
        current = vault.current()
        if current.fingerprint != release["certificateSha256"]:
            raise ValueError("Unapproved certificate")
        store = directory / "release.p12"
        store.write_bytes(current.store)
        signed = directory / "signed.apk"
        _tool(
            directory,
            [
                "sign",
                "--v1-signing-enabled",
                "false",
                "--v2-signing-enabled",
                "false",
                "--v3-signing-enabled",
                "true",
                "--v4-signing-enabled",
                "false",
                "--ks",
                str(store),
                "--ks-type",
                "PKCS12",
                "--ks-key-alias",
                vault.ALIAS,
                "--ks-pass",
                "stdin",
                "--key-pass",
                "stdin",
                "--out",
                str(signed),
                str(snapshot),
            ],
            (current.password, current.password),
        )
        manifest.signature_evidence(ROOT, signed)
        signed.rename(output)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unsigned", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        sign(args.unsigned, args.output, args.sha256)
    except Exception as error:
        print(f"Android署名に失敗しました ({type(error).__name__})", file=sys.stderr)
        return 1
    print("Android署名と証明書の照合に成功しました")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
