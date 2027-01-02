"""Render the local-only 107 front voice pack with the existing Irodori v5 runtime.

Use the repository Python. Supply the same ordered reference WAVs as the Hime
character. The checkpoint and codec must already be in the configured HF cache.
"""

import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
RIG_SHA = "c1d8c770e4a1f88ffc2d0e545d7feee079f1b72a073f42f938c4495804cd0b5d"


def captions(rig: Path) -> list[str]:
    data = rig.read_bytes()
    if hashlib.sha256(data).hexdigest() != RIG_SHA:
        raise ValueError("107 v0.6.1 の rig.js を指定してください")
    lines = list(dict.fromkeys(re.findall(r"`([^`\n]{1,35}[。！？])`", data.decode("utf8"))))
    if len(lines) != 31:
        raise ValueError("正面候補の台詞数が変わりました")
    # Caption lines come from resources/companion-front/lines.json, so the
    # spoken voice always matches the subtitle source of truth.
    catalogue = json.loads((ROOT / "resources/companion-front/lines.json").read_text("utf8"))
    extra = []
    for scene in catalogue.get("scenes", []):
        for item in scene.get("seeds", []):
            text = item if isinstance(item, str) else item["text"]
            if text:
                extra.append(text)
    return lines + [line for line in dict.fromkeys(extra) if line not in lines]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rig", type=Path)
    parser.add_argument("references", type=Path, nargs="+")
    parser.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    args = parser.parse_args()
    lines = captions(args.rig)
    refs = [str(p.resolve(strict=True)) for p in args.references]
    os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    sys.path.insert(0, str(ROOT))
    import numpy as np
    import soundfile as sf
    from huggingface_hub import hf_hub_download
    from src.vendor.irodori_tts_v5.inference_runtime import InferenceRuntime, RuntimeKey, SamplingRequest

    checkpoint = hf_hub_download("Aratako/Irodori-TTS-v5-Small", "model.safetensors", local_files_only=True)
    precision = "bf16" if args.device == "cuda" else "fp32"
    runtime = InferenceRuntime.from_key(RuntimeKey(
        checkpoint=checkpoint, model_device=args.device, model_precision=precision,
        codec_device=args.device, codec_precision=precision,
    ))
    pack = {}
    # These indices belong to the pinned script above, including the repeated-contact refusals.
    firm = {8, 14, 17, 18, 19, 20, 21, 22, 23, 24, 27, 28, 29, 30}
    firm_markers = ("恥ずかしい", "だめ", "やめて", "離して", "離れて", "おしまい",
                    "待って", "休み", "あとで", "引っ張らない", "優しく", "絡ま",
                    "汗ばん", "赤くな", "びっくりしちゃう")
    for i, text in enumerate(lines):
        result = runtime.synthesize(SamplingRequest(
            text=text, ref_wavs=refs, seed=310 + i, num_steps=24,
            style_caption="gentle, firm" if i in firm or any(m in text for m in firm_markers) else "cheerful, friendly",
        ))
        samples = result.audio.detach().float().cpu().flatten().numpy()
        if not samples.size or not np.isfinite(samples).all() or abs(samples).max() <= .01:
            raise ValueError(f"無効な音声 {text}")
        wav = io.BytesIO()
        sf.write(wav, samples, result.sample_rate, format="WAV", subtype="PCM_16")
        pack[text] = base64.b64encode(wav.getvalue()).decode("ascii")
    directory = ROOT / "artifacts" / "companion-front"
    if directory.resolve() != directory:
        raise ValueError("候補の保存先を確認してください")
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "v0.6.1-ja-full.json"
    with output.open("x", encoding="utf8") as stream:
        json.dump(pack, stream, ensure_ascii=False)
    print(output)


if __name__ == "__main__":
    main()
