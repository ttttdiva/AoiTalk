"""Read-only hardware observations. No process or device I/O on the API path."""

import hashlib
import os
import platform
import re
import shutil
from datetime import timezone
from pathlib import Path

import psutil

UNKNOWN = "未取得"

# AoiTalk Docs 8a476fff-6741-4e0b-b129-726f445ddd02. These are dated
# environment reports, never scheduler input or current free-space readings.
_VM_SLOT_BASIS: dict[str, str] = {}
# edition:personal begin personal-ai
_VM_SLOT_BASIS.update({"gpt_dots_vm": "ユーザー申告", "claude_duet_vm": "ユーザー申告（伝聞）"})
# edition:personal end personal-ai
_VM_REPORTS = {
    # edition:personal begin personal-ai
    "gpt_dots_vm": {
        "OS": "Debian 13 trixie",
        "CPU": "型番未取得・論理 CPU 9",
        "RAM": "9.7 GiB",
        "ストレージ": "作業領域 20 GiB",
        "回答時の空き": "作業領域 64 MiB（ルート一時領域は別）",
        "ブラウザ": "未取得（利用見込み）",
    },
    "claude_duet_vm": {
        "OS": "Ubuntu 24.04.5 LTS",
        "CPU": "Intel Xeon 2.30 GHz・4 コア / 4 スレッド",
        "RAM": "15 GiB（Swap なし）",
        "ストレージ": "252G",
        "回答時の空き": "61G",
        "接続方式": "Edge 拡張・Duet ブラウザ連携",
    },
    "muse_vm": {
        "回答時の空き": "7.5 GB",
        "OS": "Ubuntu 24.04.5 LTS",
        "CPU": "AMD EPYC 9D25・4 コア / 4 スレッド",
        "RAM": "7.8 GiB",
        "ストレージ": "/ (overlay) 7.5 GB",
    },
    "grok_bot_vm": {
        "回答時の空き": "122G",
        "OS": "Debian 13 trixie",
        "CPU": "Intel Xeon・8 コア / 8 スレッド",
        "RAM": "15 GiB",
        "ストレージ": "/ 128G",
        "画面": "1920 × 1200",
        "ブラウザ": "Chrome（版未取得）",
    },
    # edition:personal end personal-ai
    "pickle_vm": {
        "回答時の空き": "254G",
        "OS": "Linux 6.12.118-guest-1.2 (x86_64)",
        "CPU": "AMD EPYC 9R14・4 コア / 4 スレッド",
        "RAM": "約 3.84 GiB",
        "ストレージ": "/workspace 254G",
    },
    "cue_vm": {
        "回答時の空き": "60G",
        "OS": "Ubuntu 24.04.4 LTS",
        "CPU": "Intel Xeon 2.50 GHz・4 コア / 8 スレッド",
        "RAM": "23 GiB",
        "ストレージ": "/ 70G",
        "画面": "1280 × 800",
        "ブラウザ": "Chrome（版未取得）",
    },
}


def _gib(size):
    return f"{size / 2**30:.2f} GiB"


def host_observation():
    os_version = f"{platform.system()} {platform.release()}"
    model = cpu = display = None
    if os.name == "nt":
        import ctypes
        import winreg

        def registry(path, key):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as handle:
                    return winreg.QueryValueEx(handle, key)[0].strip()
            except OSError:
                return None

        model = registry(r"HARDWARE\DESCRIPTION\System\BIOS", "SystemProductName")
        if not model or model.casefold() in (
            "system product name",
            "to be filled by o.e.m.",
        ):
            board = registry(r"HARDWARE\DESCRIPTION\System\BIOS", "BaseBoardProduct")
            model = f"マザーボード {board}" if board else None
        cpu = registry(
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString"
        )
        edition = registry(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "EditionID")
        if edition:
            os_version += " " + edition
        metrics = ctypes.windll.user32.GetSystemMetrics
        if metrics(80):
            display = f"{metrics(80)} 画面・メイン {metrics(0)} × {metrics(1)}"
    elif platform.system() == "Linux":
        try:
            cpu = _match(r"^model name\s*:\s*(.+)", Path("/proc/cpuinfo").read_text())
            model = Path("/sys/class/dmi/id/product_name").read_text().strip()
        except OSError:
            pass
    disk = shutil.disk_usage(Path.cwd())
    return {
        "機種": model or UNKNOWN,
        "OS": os_version,
        "CPU": cpu or platform.machine(),
        "物理コア": str(psutil.cpu_count(logical=False) or UNKNOWN),
        "論理 CPU": str(psutil.cpu_count(logical=True) or UNKNOWN),
        "画面": display or UNKNOWN,
        "作業ドライブ": _gib(disk.total),
        "作業ドライブ空き": _gib(disk.free),
    }


# One fixed, read-only shell command per authorized transport. Never request
# account data, apps, activity dumps or a complete set of system properties.
_PHONE_COMMAND = (
    "for key in ro.serialno ro.product.model ro.build.version.release "
    "ro.build.version.sdk ro.soc.model ro.kernel.qemu ro.boot.qemu; do "
    'echo "$key=$(getprop $key)"; done; '
    "echo cores=$(getconf _NPROCESSORS_CONF); grep '^MemTotal:' /proc/meminfo; "
    "wm size; df -k /data; dumpsys battery | grep -E ' (level|scale):'; "
    "dumpsys SurfaceFlinger | grep -Em 1 '^GLES:|^ +Name: (Mali|Adreno|PowerVR)' || true"
)


def _match(pattern, output):
    match = re.search(pattern, output, re.MULTILINE)
    return match[1].strip() if match else ""


def phone_observation(adb, serial, command):
    output = command([adb, "-s", serial, "shell", _PHONE_COMMAND])
    props = dict(re.findall(r"^(ro\.[a-z.]+|cores)=(.*)$", output, re.MULTILINE))
    hardware = props.get("ro.serialno", "").strip()
    digest = (
        hashlib.sha256(hardware.encode()).hexdigest()
        if hardware and hardware != "unknown"
        else None
    )
    emulator = serial.startswith("emulator-") or "1" in (
        props.get("ro.kernel.qemu"),
        props.get("ro.boot.qemu"),
    )
    release = props.get("ro.build.version.release")
    sdk = props.get("ro.build.version.sdk")
    ram = _match(r"^MemTotal:\s*(\d+) kB", output)
    disk = re.search(
        r"^\S+\s+(\d+)\s+\d+\s+(\d+)\s+\d+%\s+/data(?:/\S*)?\s*$", output, re.MULTILINE
    )
    level = _match(r"^\s*level: (\d+)", output)
    scale = _match(r"^\s*scale: (\d+)", output)
    battery = UNKNOWN
    if level and scale and 0 <= int(level) <= int(scale) and int(scale):
        battery = f"{100 * int(level) / int(scale):.0f}%"
    return digest, {
        "種別": "エミュレーター" if emulator else ("実機" if release else UNKNOWN),
        "機種": props.get("ro.product.model") or UNKNOWN,
        "OS": (f"Android {release}" + (f" (API {sdk})" if sdk else ""))
        if release
        else UNKNOWN,
        "SoC": props.get("ro.soc.model") or UNKNOWN,
        "論理 CPU": props.get("cores") or UNKNOWN,
        "GPU": _match(r"^GLES:[^,]*,\s*([^,\n]+)", output)
        or _match(r"^ +Name: (.+)", output)
        or UNKNOWN,
        "RAM": _gib(int(ram) * 1024) if ram else UNKNOWN,
        "画面": _match(r"^Physical size: (\d+x\d+)", output).replace("x", " × ")
        or UNKNOWN,
        "/data": _gib(int(disk[1]) * 1024) if disk else UNKNOWN,
        "/data 空き": _gib(int(disk[2]) * 1024) if disk else UNKNOWN,
        "バッテリー": battery,
    }


def _utc(value):
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


# Spec row naming the first ledger row of one physical phone. The value is a
# resource id the reader already receives, never the hardware digest.
SAME_DEVICE = "同一端末"
# Serials many devices share, so equality does not prove one piece of hardware.
_SHARED_SERIALS = {
    hashlib.sha256(value.encode()).hexdigest()
    for value in ("unknown", "null", "none", "0", "0123456789ABCDEF", "0123456789abcdef")
}
_EMULATOR_ROW = re.compile(
    r"device:(?:emulator-|localhost[:.]|127\.|\[?::1\]?:)", re.IGNORECASE
)
_EMULATOR_MODEL = re.compile(r"sdk_|android[ _]sdk|emulator|emu64", re.IGNORECASE)


def _maybe_emulator(resource):
    """Images of one emulator share a serial, so they never prove one device."""
    specs = (resource.snapshot or {}).get("specs")
    return bool(
        _EMULATOR_ROW.match(resource.id)
        or _EMULATOR_MODEL.match(resource.name or "")
        or (isinstance(specs, dict) and specs.get("種別") == "エミュレーター")
    )


def same_devices(resources):
    """Map ADB rows with the same hardware serial to one representative id.

    One phone gets a row per transport (USB serial, IP:port, every mDNS name).
    Only the recorded digest of its own serial is proof. Names, models and
    addresses are never compared, and no row is changed or removed.
    """
    groups = {}
    for resource in resources:
        digest = (resource.details or {}).get("hardware_digest")
        if (
            resource.kind == "device"
            and isinstance(digest, str)
            and re.fullmatch(r"[0-9a-f]{64}", digest)
            and digest not in _SHARED_SERIALS
        ):
            groups.setdefault(digest, []).append(resource)
    return {
        row.id: min(member.id for member in rows)
        for rows in groups.values()
        if len(rows) > 1 and not any(map(_maybe_emulator, rows))
        for row in rows
    }


def device_specs(resource, now):
    details, snap = resource.details or {}, resource.snapshot or {}
    stamp = resource.snapshot_at
    fresh = (
        stamp
        and 0 <= (_utc(now) - _utc(stamp)).total_seconds() <= 60
        and not snap.get("offline")
    )
    specs = {
        "観測日時": _utc(stamp).strftime("%Y-%m-%d %H:%M:%S UTC") if stamp else UNKNOWN
    }
    if resource.kind == "vm":
        report = _VM_REPORTS.get(details.get("public_kind"))
        specs["接続方式"] = "リモート VM"
        if report:
            specs["参考値"] = "2026-12-17・各 Agent の回答"
            specs.update(report)
            specs.setdefault("画面", UNKNOWN)
            specs.setdefault("ブラウザ", UNKNOWN)
            specs["サブ枠の初期値の根拠"] = _VM_SLOT_BASIS.get(details["public_kind"], "暫定")
        specs["GPU / VRAM"] = UNKNOWN
        specs["空き容量"] = UNKNOWN
        return specs
    if resource.kind == "device":
        serial = resource.id.removeprefix("device:")
        emulator = serial.startswith("emulator-")
        specs["接続方式"] = (
            "ADB"
            if emulator
            else (
                "無線 ADB"
                if ":" in serial or "_adb-tls-connect" in serial
                else "USB ADB"
            )
        )
        specs["種別"] = "エミュレーター" if emulator else UNKNOWN
        for key in (
            "機種",
            "OS",
            "SoC",
            "論理 CPU",
            "GPU",
            "RAM",
            "画面",
            "/data",
            "/data 空き",
            "バッテリー",
        ):
            specs[key] = UNKNOWN
    else:
        specs["接続方式"] = (
            "ローカル管理 Chromium（オンデマンド起動）"
            if resource.kind == "browser"
            else "ローカル"
        )
    if resource.kind == "cpu":
        for key in (
            "機種",
            "OS",
            "CPU",
            "物理コア",
            "論理 CPU",
            "画面",
            "作業ドライブ",
            "作業ドライブ空き",
        ):
            specs[key] = UNKNOWN
    if fresh and isinstance(snap.get("specs"), dict):
        for key in specs.keys() - {"観測日時", "接続方式"}:
            value = snap["specs"].get(key)
            if isinstance(value, str) and value.strip() and value.isprintable():
                specs[key] = value[:120]
    if resource.kind == "ram":
        specs["RAM"] = _gib(resource.slots * 2**20) if fresh else UNKNOWN
        free = snap.get("free_slots")
        specs["RAM 利用可能"] = (
            _gib(free * 2**20) if fresh and isinstance(free, (int, float)) else UNKNOWN
        )
    if resource.kind in ("cpu", "gpu"):
        usage = snap.get("utilization")
        specs["使用率"] = (
            f"{usage:g}%" if fresh and isinstance(usage, (float, int)) else UNKNOWN
        )
    if resource.kind == "gpu":
        specs["GPU"] = resource.name
        specs["VRAM"] = f"{resource.vram_mb:g} MiB" if resource.vram_mb else UNKNOWN
        free = snap.get("free_vram_mb")
        specs["VRAM 空き"] = (
            f"{free:g} MiB" if fresh and isinstance(free, (float, int)) else UNKNOWN
        )
    return specs
