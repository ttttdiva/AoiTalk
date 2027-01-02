"""Inspect or prepare the managed Qwen4 UD Strata profile without model downloads."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.llm.openai_compatible_local_profiles import STRATA_QWEN4_UD_MODEL_ID
from src.services.strata_qwen4_ud import source_files, verify_install
from src.services.strata_runtime import run_strata_setup, strata_prepared_config, strata_settings
from src.shared_local_runtime.registry import SnapshotConfig


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--prepare", action="store_true", help="Generate the local artifacts and launch config")
    action.add_argument("--engine-only", action="store_true", help="Verify the installed engine signature and version")
    parser.add_argument("--model-root", default=r"F:\AI\models\Cold_F\llm")
    parser.add_argument("--runtime-root", help="Match AoiTalk's configured runtime root when overridden")
    parser.add_argument("--vision", choices=("cpu", "none"), default="cpu")
    parser.add_argument("--gguf-dir", help="Folder containing the SC117 shards and sidecars")
    parser.add_argument("--data-dir", help="Separate folder for prepared runtime files")
    parser.add_argument("--mtp", action=argparse.BooleanOptionalAction, default=True, help="Use Unsloth Q8_0 MTP")
    parser.add_argument("--mtp-spec", type=int, default=3)
    parser.add_argument("--ple-io", choices=("direct", "mmap", "ram"), default="direct")
    args = parser.parse_args()
    model = STRATA_QWEN4_UD_MODEL_ID
    config = SnapshotConfig({"openai_compatible_local": {
        "runtime_root": args.runtime_root,
        "llama_cpp": {"model_root": args.model_root},
        "strata": {"qwen4_ud": {
            "data_dir": args.data_dir, "gguf_dir": args.gguf_dir,
            "vision": args.vision, "mtp_enabled": args.mtp,
            "mtp_spec": args.mtp_spec, "ple_io": args.ple_io,
        }},
    }})
    report = {"profile": model, "ok": False}
    try:
        settings = strata_settings(config, model=model)
        report.update({key: settings[key] for key in (
            "source_root", "executable", "data_dir", "config_path", "vision", "mtp_enabled",
        )})
        if args.engine_only:
            verify_install(settings, full=True)
            report.update(engine_verified=True, engine_version=settings["engine_version"])
        else:
            report["inputs"] = {
                role: {"path": str(path), "expected_bytes": size, "sha256": digest,
                       "actual_bytes": path.stat().st_size if path.is_file() else None}
                for role, (path, size, digest) in source_files(settings).items()
            }
            if args.prepare:
                from src.service_manager import validate_strata_setup_safety

                validate_strata_setup_safety(config, model=model)
                run_strata_setup(settings)
            prepared = strata_prepared_config(settings)
            report.update(prepared=True, engine_model=prepared["model_name"], aliases=prepared["aliases"])
        report["ok"] = True
    except (OSError, RuntimeError, ValueError) as exc:
        report["error"] = str(exc)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
