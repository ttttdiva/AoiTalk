"""One dedicated Windows account owns the mobile signing identity.

The public CLI prints only the SHA-256 of the certificate. Creation is explicit,
exclusive and independent of packaging. A missing or unreadable credential must
never cause a build to generate a new identity.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import secrets
import stat
import sys

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID

PURPOSE = b"AoiTalk.com.aoitalk.mobile.release.v1"
ALIAS = "aoitalk-release"
FLAGS = 1  # CRYPTPROTECT_UI_FORBIDDEN, user scope (never local machine)
FILE = "android-release-v1.dpapi"


@dataclass(frozen=True)
class Identity:
    fingerprint: str
    store: bytes = field(repr=False)
    password: bytes = field(repr=False)

    @classmethod
    def read(cls, payload: bytes) -> Identity:
        password, separator, store = payload.partition(b"\n")
        if not separator or len(password) != 64 or not store:
            raise ValueError("Invalid credential envelope")
        key, cert, extra = pkcs12.load_key_and_certificates(store, password)
        if not isinstance(key, rsa.RSAPrivateKey) or not cert or extra:
            raise ValueError("Invalid signing identity")
        if key.public_key() != cert.public_key() or key.key_size < 3072:
            raise ValueError("Certificate does not match its key")
        cert.verify_directly_issued_by(cert)
        return cls(cert.fingerprint(hashes.SHA256()).hex(), store, password)


def _generate() -> bytes:
    key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "AoiTalk Mobile Release"),
            x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "com.aoitalk.mobile"),
        ]
    )
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365 * 40))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    password = secrets.token_hex(32).encode("ascii")
    store = pkcs12.serialize_key_and_certificates(
        ALIAS.encode("ascii"),
        key,
        cert,
        None,
        serialization.BestAvailableEncryption(password),
    )
    return password + b"\n" + store


def _attributes():
    import win32api
    import win32con
    import win32security

    token = win32security.OpenProcessToken(
        win32api.GetCurrentProcess(), win32con.TOKEN_QUERY
    )
    try:
        owner = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()
    sid = win32security.ConvertSidToStringSid(owner)
    descriptor = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
        f"D:P(A;;FA;;;{sid})(A;;FA;;;SY)", win32security.SDDL_REVISION_1
    )
    attrs = win32security.SECURITY_ATTRIBUTES()
    attrs.SECURITY_DESCRIPTOR = descriptor
    attrs.bInheritHandle = False
    return attrs


def _local_dir() -> Path:
    from win32com.shell import shell, shellcon

    # Use the same application-owned key store as field encryption, with a
    # separate file and entropy. Never accept an environment path from a build.
    location = (
        Path(shell.SHGetFolderPath(0, shellcon.CSIDL_APPDATA, 0, 0))
        / "AoiTalk"
        / "keys"
    )
    check_directory(location)
    return location


def check_directory(path: Path) -> None:
    if not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts:
        raise ValueError("Expected an absolute owned directory")
    for directory in (*reversed(path.parents), path):
        info = directory.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
        ):
            raise ValueError("Signing storage may not contain links")


def private_directory(path: Path) -> None:
    import win32file

    check_directory(path.parent)
    win32file.CreateDirectory(str(path), _attributes())
    check_directory(path)


def _unseal(data: bytes) -> Identity:
    import win32crypt

    _, payload = win32crypt.CryptUnprotectData(data, PURPOSE, None, None, FLAGS)
    return Identity.read(payload)


def current() -> Identity:
    target = _local_dir() / FILE
    info = target.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_file_attributes & 0x400
        or info.st_nlink != 1
        or not 1 <= info.st_size <= 65536
    ):
        raise ValueError("Invalid mobile signing store")
    return _unseal(target.read_bytes())


def write_protected(target: Path, sealed: bytes) -> None:
    """Create one sealed record in the private key store, never replace a credential."""
    import win32con
    import win32file

    folder = _local_dir()
    if target != folder / FILE:
        raise ValueError("unexpected signing credential")
    if os.path.lexists(target):
        raise FileExistsError("The mobile signing identity already exists")
    staging = folder / (target.name + "." + secrets.token_hex(16))
    handle = win32file.CreateFile(
        str(staging),
        win32con.GENERIC_WRITE,
        0,
        _attributes(),
        win32con.CREATE_NEW,
        win32con.FILE_ATTRIBUTE_NORMAL,
        None,
    )
    try:
        try:
            _, written = win32file.WriteFile(handle, sealed)
            if written != len(sealed):
                raise OSError("Incomplete encrypted signing store")
            win32file.FlushFileBuffers(handle)
        finally:
            handle.Close()
        if staging.read_bytes() != sealed:
            raise ValueError("Failed to validate protected record")
        staging.rename(target)
    finally:
        staging.unlink(missing_ok=True)


def initialize() -> str:
    import win32crypt

    target = _local_dir() / FILE
    if os.path.lexists(target):
        raise FileExistsError("The mobile signing identity already exists")
    sealed = win32crypt.CryptProtectData(
        _generate(), "AoiTalk Android", PURPOSE, None, None, FLAGS
    )
    expected = _unseal(sealed).fingerprint
    write_protected(target, sealed)
    if current().fingerprint != expected:
        raise ValueError("Protected certificate did not survive reload")
    return expected


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "fingerprint"))
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Windows CurrentUser DPAPI is required")
    try:
        print(initialize() if args.action == "create" else current().fingerprint)
    except FileExistsError:
        print("配布鍵は既に存在します。上書きしません。", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"署名情報の処理に失敗しました ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
