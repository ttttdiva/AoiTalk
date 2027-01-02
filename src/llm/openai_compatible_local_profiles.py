"""Platform-aware profiles for OpenAI-compatible local LLM servers."""

from __future__ import annotations

import copy
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .strata_manifest import STRATA_DEEPSEEK_MANIFEST, STRATA_MANIFEST
# edition:personal begin personal
from src.runtime_paths import HOME_ROOT
# edition:personal end personal
from .basalt_profile import basalt_base_url, is_basalt_model

DEFAULT_OPENAI_COMPATIBLE_LOCAL_BASE_URL = "http://127.0.0.1:8080/v1"
EXO_BASE_URL = "http://127.0.0.1:52415/v1"
MLX_LM_BASE_URL = DEFAULT_OPENAI_COMPATIBLE_LOCAL_BASE_URL
FREETOKEN_MINIMUM_VERSION = "0.1.2"
FREETOKEN_DEFAULT_HOST = "127.0.0.1"
FREETOKEN_DEFAULT_PORT = 1919
FREETOKEN_DEFAULT_READINESS_TIMEOUT = 180.0
FREETOKEN_BASE_URL = "http://127.0.0.1:1919/v1"
FREETOKEN_QWEN3_06B_MODEL_ID = "Qwen/Qwen3-0.6B"

# Strata is a runtime of this transport, never a separate LLM client.
STRATA_SOURCE_REPOSITORY = STRATA_MANIFEST.repository
STRATA_SOURCE_REVISION = STRATA_MANIFEST.revision
STRATA_DEFAULT_MODEL = "qwen3.8-flash-next-iq2_xs"
STRATA_DEEPSEEK_SOURCE_REPOSITORY = STRATA_DEEPSEEK_MANIFEST.repository
STRATA_DEEPSEEK_SOURCE_REVISION = STRATA_DEEPSEEK_MANIFEST.revision
STRATA_DEEPSEEK_ENGINE_VERSION = STRATA_DEEPSEEK_MANIFEST.engine_version
STRATA_DEEPSEEK_ENGINE_ARCHIVE_SHA256 = (
    "57bfba85e1f5998c2e198a18ab125af2b5da32167370cdf5802af87ba8dc3480"
)
STRATA_DEEPSEEK_COMPONENT_MANIFEST_SHA256 = (
    "84e9ba10a67871f5d2777dc6573b3a604ce8cec01a987b6deefffd932d2d8b55"
)
STRATA_DEEPSEEK_BUILD_ID = "d2d198a49+dsv41+cuda13.0"
STRATA_DEEPSEEK_CONTROL_ARCHIVE_SHA256 = (
    "992405e03630ec41e318d90dc91cda21b232d3a3f409d27b48d82d1274afeaab"
)
STRATA_DEEPSEEK_FEED_KEY_ID = "5d1bc23abbeffd0d"
STRATA_DEEPSEEK_MODEL_ID = "deepseek-v4.1-flash-1017-local-iq2_xs"
STRATA_DEEPSEEK_MODEL_LABEL = "DeepSeek V4.1 Flash 1017 (Local IQ2_XS)"
STRATA_DEEPSEEK_SHARDS = [
    "DeepSeek-V4.1-Flash-1017-GSQ-RCO-IQ2_XS-00001-of-00004.gguf",
    "DeepSeek-V4.1-Flash-1017-GSQ-RCO-IQ2_XS-00002-of-00004.gguf",
    "DeepSeek-V4.1-Flash-1017-GSQ-RCO-IQ2_XS-00003-of-00004.gguf",
    "DeepSeek-V4.1-Flash-1017-GSQ-RCO-IQ2_XS-00004-of-00004.gguf",
]
STRATA_DEEPSEEK_PACK_RECIPE = {
    # These names are intentionally explicit.  The pack command passes shard
    # basenames to the upstream tool so it never copies or relocates the
    # user's large GGUF files.
    "shards": list(STRATA_DEEPSEEK_SHARDS),
    "engram": "DeepSeek-V4.1-Flash-Engram-IQ4_NL.gguf",
    "engram_meta": (
        "UD-Q8_K_XL/DeepSeek-V4.1-Flash-1017-UD-Q8_K_XL-00001-of-00009.gguf"
    ),
    "dspark": "dspark-DeepSeek-V4.1-Flash-1017-Q8_0.gguf",
    "noise_token": 128799,
    "markov_rank": 256,
    "output_dir": "strata-pack-iq2-xs",
    "expert_profile": "data/dsv41/profile-2.25.bin",
    "required_files": (
        "ds4.txt",
        "tensors.txt",
        "engram.bin",
        "expert-profile.bin",
    ),
    "tokenizer_files": (
        "vocab.json",
        "merges.txt",
        "token_type.json",
        "tokenizer.json",
        "chat_template.jinja",
    ),
}
STRATA_MODEL_PROFILES: Dict[str, Dict[str, Any]] = {
    f"qwen3.8-flash-next-{quant.lower()}": {
        "id": f"qwen3.8-flash-next-{quant.lower()}",
        "label": f"Strata / Qwen3.8-Flash-Next {quant}",
        "description": "Strata公式setupで準備するWindows/Linux専用runtime。大容量モデルの初回準備が必要です。",
        "runtime": "strata",
        "served_alias": f"qwen3.8-flash-next-{quant.lower()}",
        "source_repository": STRATA_SOURCE_REPOSITORY,
        "source_revision": STRATA_SOURCE_REVISION,
        "source_url": f"https://github.com/{STRATA_SOURCE_REPOSITORY}/tree/{STRATA_SOURCE_REVISION}",
        "model_format": "GGUF",
        "setup_family": "qwen",
        "setup_model": quant,
        "config_filename": f"strata-{quant.lower()}.json",
        "default_context_size": 32768,
        "native_context_size": 262144,
        "download_gb": size,
        "capabilities": {"reasoning": True, "tools": True, "media": {"image": False, "audio": False}},
        # Plain Strata chat does not need the generic verifier round.  Work,
        # review, and explicit tool-required turns still use their own policy.
        "chat_agentic_completion_review_enabled": False,
    }
    for quant, size in (("Q2_0", 66.4), ("IQ2_XS", 68.0), ("IQ3_XXS", 75.8), ("IQ3_S", 83.6))
}
STRATA_QWEN4_MODEL_ID = "qwen4-35b-a3b-balanced"
STRATA_MODEL_PROFILES[STRATA_QWEN4_MODEL_ID] = {
    "id": STRATA_QWEN4_MODEL_ID,
    "served_alias": STRATA_QWEN4_MODEL_ID,
    "label": "Strata / Qwen4-35B-A3B Balanced (PLE Q8・MTP)",
    "description": "Windows CUDA向け。Strata TerminalとQ4専用エンジンを使用します。",
    "runtime": "strata",
    "model_format": "Strata",
    "setup_family": "qwen4-35b-a3b",
    "setup_model": "Balanced",
    "source_repository": STRATA_SOURCE_REPOSITORY,
    "source_revision": "117c554a849ee34b46be7055de552d32fb1aa2b1",
    "source_release_tag": "v0.2.27",
    "source_url": "https://github.com/Niko1221/Strata/releases/tag/v0.2.27",
    "model_repository": "strata-engine/Qwen4-35B-A3B-Strata",
    "model_revision": "e41f3637798568c4e0f7844bf14c217bbbe0f69e",
    "control_version": "0.1.74.4",
    "engine_version": "0.1.74",
    "config_filename": f"strata-{STRATA_QWEN4_MODEL_ID}.json",
    "default_context_size": 32768,
    "native_context_size": 524288,
    "default_port": 8094,
    "download_gb": 44.40,
    "mtp_download_gb": 0.38,
    "runtime_download_gb": 0.0,
    "setup_notice": "Strata Terminal 0.2.27、q4_lite 0.1.74、Balanced・PLE Q8・MTP（計約44.8 GB）を使用します。",
    "capabilities": {"reasoning": True, "tools": True, "media": {"image": False, "audio": False}},
    "chat_agentic_completion_review_enabled": False,
}


STRATA_HY4_MODEL_ID = "hy4-flash-sq-96"
STRATA_MODEL_PROFILES[STRATA_HY4_MODEL_ID] = {
    "id": STRATA_HY4_MODEL_ID,
    "served_alias": STRATA_HY4_MODEL_ID,
    "label": "Strata / Hy4-Flash SQ-96 (Engram Q8・Vision)",
    "description": "Strata Terminal 0.2.28 と Hy4 エンジンで実行します。",
    "runtime": "strata", "model_format": "Strata",
    "setup_family": "hy4-flash", "setup_model": "SQ-96",
    "source_repository": STRATA_SOURCE_REPOSITORY,
    "source_revision": "e654c31", "source_release_tag": "v0.2.28",
    "source_url": "https://github.com/Niko1221/Strata/releases/tag/v0.2.28",
    "model_repository": "strata-engine/Hy4-Flash-Strata",
    "model_revision": "995bac227ab7e0d221772be641e2b5954a9fac06",
    "control_version": "0.1.75.0", "engine_version": "0.1.67",
    "config_filename": f"strata-{STRATA_HY4_MODEL_ID}.json",
    "default_context_size": 32768, "native_context_size": 1048576,
    "default_port": 8095, "download_gb": 158.1,
    "capabilities": {"reasoning": True, "tools": True, "media": {"image": True, "audio": False}},
    "chat_agentic_completion_review_enabled": False,
}


def strata_model_profile(model: str | None = None) -> Optional[Dict[str, Any]]:
    return copy.deepcopy(STRATA_MODEL_PROFILES.get(str(model or "").strip().lower()))


def strata_model_profiles() -> List[Dict[str, Any]]:
    # Every registered profile is listed in settings; whether it appears in
    # chat is decided by on-disk installation proof, never by a retired list.
    return copy.deepcopy(list(STRATA_MODEL_PROFILES.values()))


# llama.cpp/llama-server is deliberately modelled as one runtime of the
# existing OpenAI-compatible local provider.  Model-specific launch and UI
# metadata lives in this registry so adding another GGUF normally only needs a
# profile entry (rather than model-ID branches in each layer).
LLAMA_CPP_MUSE_GLIMMER_MODEL_ALIAS = "muse-glimmer-30b"
LLAMA_CPP_MUSE_GLIMMER_MODEL_FILENAME = "muse-glimmer-30B-kquant-17gb.gguf"
# edition:personal begin personal
LLAMA_CPP_QWEN38_MODEL_ALIAS = "qwen3.8-27b-heretic-uncensored"
LLAMA_CPP_QWEN38_MODEL_FILENAME = "Qwen3.8-27B-Heretic-Q4_K_M.gguf"
# edition:personal end personal
LLAMA_CPP_QWEN38_OFFICIAL_MODEL_ALIAS = "qwen3.8-27b"
LLAMA_CPP_QWEN38_OFFICIAL_MODEL_FILENAME = "Qwen3.8-27B-UD-Q4_K_XL.gguf"
LLAMA_CPP_QWEN38_OFFICIAL_MMPROJ_FILENAME = "mmproj-F16.gguf"
LLAMA_CPP_QWEN38_OFFICIAL_SOURCE_REVISION = "4ca720788d1e01f1bff70c033e0d0028fd02e502"
LLAMA_CPP_QWEN38_OFFICIAL_MODEL_SIZE_BYTES = 17_559_178_144
LLAMA_CPP_QWEN38_OFFICIAL_MODEL_SHA256 = (
    "3f227079003add2511437e5b1e94812e363385225bf6a9b47b0054a72bc8b01e"
)
LLAMA_CPP_QWEN38_OFFICIAL_MMPROJ_SIZE_BYTES = 927_607_488
LLAMA_CPP_QWEN38_OFFICIAL_MMPROJ_SHA256 = (
    "cbb841a9ee0636b2ec172f5bb8df2ea8dfeb01e90fe7c6126581d662a0b4e43e"
)
LLAMA_CPP_QWEN38_OFFICIAL_MTP_REPOSITORY = "ggml-org/Qwen3.8-27B-GGUF"
LLAMA_CPP_QWEN38_OFFICIAL_MTP_REVISION = "efbb3b1f70a21d97fd4495240648405f7228554f"
# ggml-org's day-zero Qwen4 artifacts, pinned to the downloaded revision.
LLAMA_CPP_QWEN4_GSQ_ALIAS = "qwen4-35b-a3b-gsq-rco-q3_k"
LLAMA_CPP_QWEN4_GSQ_SHARDS = [
    "Qwen4-35B-A3B-GSQ-RCO-Q3_K-00001-of-00002.gguf",
    "Qwen4-35B-A3B-GSQ-RCO-Q3_K-00002-of-00002.gguf",
]
LLAMA_CPP_QWEN4_MODEL_ALIAS = "qwen4-35b-a3b"
LLAMA_CPP_QWEN4_MODEL_FILENAME = "Qwen4-35B-A3B-Q4_K_M.gguf"
LLAMA_CPP_QWEN4_REPOSITORY = "ggml-org/Qwen4-35B-A3B-GGUF"
LLAMA_CPP_QWEN4_REVISION = "139730111990ae9f6dee8c4660d15a3b7a127c95"
LLAMA_CPP_QWEN4_MODEL_SIZE_BYTES = 36_007_915_136
LLAMA_CPP_QWEN4_MODEL_SHA256 = "064e8f1ca0dd253ca8e6ee0120824aec43c005163654e69f7f770bf640197dea"
LLAMA_CPP_QWEN4_MMPROJ_FILENAME = "mmproj-Qwen4-35B-A3B-BF16.gguf"
LLAMA_CPP_QWEN4_MMPROJ_SIZE_BYTES = 902_822_368
LLAMA_CPP_QWEN4_MMPROJ_SHA256 = "1beaf1fe78ba5a6adfbcf3dd58e40997562f015bb1c126253d55fd11f4d186ab"
LLAMA_CPP_QWEN4_MTP_FILENAME = "mtp-Qwen4-35B-A3B-Q4_K_M.gguf"
LLAMA_CPP_HEMMINGWAY1_MODEL_ALIAS = "hemmingway-1"
LLAMA_CPP_HEMMINGWAY1_MODEL_FILENAME = "Altworld_Hemmingway-1-Q4_K_M.gguf"
LLAMA_CPP_HEMMINGWAY1_SOURCE_REVISION = "259605e26a47f2dcc8731ae1aa7305f8047d2c6d"
LLAMA_CPP_HEMMINGWAY1_MODEL_SIZE_BYTES = 17_442_400_320
LLAMA_CPP_HEMMINGWAY1_MODEL_SHA256 = (
    "c029ba6cc24bc022a65d00e4d81796ff0bd678e371a36c9a7d1119a0acc7085e"
)
LLAMA_CPP_QWEN38_FLASH_NEXT_MODEL_ALIAS = "qwen3.8-flash-next"
LLAMA_CPP_QWEN38_FLASH_NEXT_MODEL_FILENAME = "Qwen3.8-Flash-Next-UD-IQ4_XS-00001-of-00003.gguf"
LLAMA_CPP_QWEN38_FLASH_NEXT_MODEL_FILENAMES = [
    "Qwen3.8-Flash-Next-UD-IQ4_XS-00001-of-00003.gguf",
    "Qwen3.8-Flash-Next-UD-IQ4_XS-00002-of-00003.gguf",
    "Qwen3.8-Flash-Next-UD-IQ4_XS-00003-of-00003.gguf",
]
# The qwen4exp NextN/MTP implementation is currently available only from
# llama.cpp PR #27836.  Keep this pin inside the nested MTP contract: the
# ordinary Flash-Next profile remains compatible with official b10660+.
LLAMA_CPP_QWEN38_FLASH_NEXT_MTP_REQUIRED_COMMIT = (
    "1d8de7c1b0c7d2febf8f983174d8e6a711e2b1af"
)
LLAMA_CPP_QWEN38_FLASH_NEXT_MTP_MODEL_FILENAME = (
    "Qwen3.8-Flash-Next-UD-IQ4_XS-MTP-00001-of-00004.gguf"
)
LLAMA_CPP_QWEN38_FLASH_NEXT_MTP_MODEL_FILENAMES = [
    "Qwen3.8-Flash-Next-UD-IQ4_XS-MTP-00001-of-00004.gguf",
    "Qwen3.8-Flash-Next-UD-IQ4_XS-MTP-00002-of-00004.gguf",
    "Qwen3.8-Flash-Next-UD-IQ4_XS-MTP-00003-of-00004.gguf",
    "Qwen3.8-Flash-Next-UD-IQ4_XS-MTP-00004-of-00004.gguf",
]
# edition:personal begin personal
LLAMA_CPP_QWEN38_FLASH_NEXT_UNCENSORED_MODEL_ALIAS = (
    "qwen3.8-flash-next-uncensored"
)
LLAMA_CPP_QWEN38_FLASH_NEXT_UNCENSORED_MODEL_FILENAME = (
    "Qwen3.8-Flash-Next-Uncensored-IQ4_XS-00001-of-00003.gguf"
)
LLAMA_CPP_QWEN38_FLASH_NEXT_UNCENSORED_MODEL_FILENAMES = [
    "Qwen3.8-Flash-Next-Uncensored-IQ4_XS-00001-of-00003.gguf",
    "Qwen3.8-Flash-Next-Uncensored-IQ4_XS-00002-of-00003.gguf",
    "Qwen3.8-Flash-Next-Uncensored-IQ4_XS-00003-of-00003.gguf",
]
# Published Hugging Face file sizes are kept as constants for documentation
# and download-plan tests.  They are not used as a runtime trust decision:
# Hugging Face's signed metadata remains the source of truth for bytes.
LLAMA_CPP_QWEN38_FLASH_NEXT_UNCENSORED_MODEL_FILE_SIZES = [
    44_766_155_936,
    44_735_995_008,
    7_971_004_256,
]
# Spelling aliases for callers that use the dotted model family notation.
LLAMA_CPP_QWEN3_8_MODEL_ALIAS = LLAMA_CPP_QWEN38_MODEL_ALIAS
LLAMA_CPP_QWEN3_8_MODEL_FILENAME = LLAMA_CPP_QWEN38_MODEL_FILENAME
# edition:personal end personal
LLAMA_CPP_GEMMA4_MODEL_ALIAS = "gemma-4-26b-a4b-it-qat-q4-0"
LLAMA_CPP_GEMMA4_MODEL_FILENAME = "gemma-4-26B_q4_0-it.gguf"
# edition:personal begin nsfw
LLAMA_CPP_MELODY1437_MODEL_ALIAS = "melody1437-26b-a4b-v2.0"
LLAMA_CPP_MELODY1437_MODEL_FILENAME = "Melody1437-26B-A4B-v2.0-Q8_0.gguf"
LLAMA_CPP_DARK_SCARLETT_27B_V2_MODEL_ALIAS = "dark-scarlett-27b-v2.0"
LLAMA_CPP_DARK_SCARLETT_27B_V2_MODEL_FILENAME = (
    "Dark-Scarlett-27B-v2.0-Q4_K_M.gguf"
)
LLAMA_CPP_DARK_SCARLETT_27B_V2_MMPROJ_FILENAME = (
    "MMPROJ-Dark-Scarlett-27B-v2.0-Q8_0.gguf"
)
LLAMA_CPP_DARK_SCARLETT_27B_V2_SOURCE_REVISION = (
    "5aa0350de88b22bfbb717de29e02f9666718c8ad"
)
LLAMA_CPP_DARK_SCARLETT_27B_V2_MODEL_SIZE_BYTES = 16_810_714_336
LLAMA_CPP_DARK_SCARLETT_27B_V2_MODEL_SHA256 = (
    "464c09dd5fb42bd8b8e61b8d3c6e368c75d1089a3cf5ed01bd47ac0c9b46739b"
)
LLAMA_CPP_DARK_SCARLETT_27B_V2_MMPROJ_SIZE_BYTES = 629_247_040
LLAMA_CPP_DARK_SCARLETT_27B_V2_MMPROJ_SHA256 = (
    "08af092b6bf0e29ef907170e2e0ef8c284333779962fcf7dac4a05a759056637"
)
LLAMA_CPP_DARK_SCARLETT_26B_A4B_V1_MODEL_ALIAS = "dark-scarlett-26b-a4b-v1.0"
LLAMA_CPP_DARK_SCARLETT_26B_A4B_V1_MODEL_FILENAME = (
    "Dark-Scarlett-v1.0-26B-A4B-Q4_K_M.gguf"
)
# edition:personal end nsfw
LLAMA_CPP_BONSAI25_MODEL_ALIAS = "bonsai-2.5-27b-ternary"
LLAMA_CPP_BONSAI25_MODEL_FILENAME = "Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf"
LLAMA_CPP_BONSAI25_MMPROJ_FILENAME = "Ternary-Bonsai-2.5-27B-mmproj-Q8_0.gguf"
LLAMA_CPP_BONSAI25_SOURCE_REVISION = "28a7093cc25bc151cc2b284c5570f12ce343fdcf"
LLAMA_CPP_BONSAI25_MODEL_SIZE_BYTES = 6_232_818_944
LLAMA_CPP_BONSAI25_MODEL_SHA256 = (
    "e0fc5f3d47b9c926d52677d303b19df356a2376614b3e1cb9973865fc04ca431"
)
LLAMA_CPP_BONSAI25_MMPROJ_SIZE_BYTES = 629_246_976
LLAMA_CPP_BONSAI25_MMPROJ_SHA256 = (
    "6807ede61d570bb86ba34b756a0fa109edc33668604de867c6ea6d8f1d631903"
)
# Liquid AI's official LFM2.5-24B-A2B GGUF profile.  Keep the quantization
# in the stable ID because the selected Q6_K artifact is a distinct managed
# model from the other official quantizations in the same repository.
LLAMA_CPP_LFM25_24B_A2B_Q6K_MODEL_ALIAS = "lfm2.5-24b-a2b-q6_k"
LLAMA_CPP_LFM25_24B_A2B_Q6K_MODEL_FILENAME = "LFM2.5-24B-A2B-Q6_K.gguf"
LLAMA_CPP_LFM25_24B_A2B_Q6K_SOURCE_REPOSITORY = (
    "LiquidAI/LFM2.5-24B-A2B-GGUF"
)
LLAMA_CPP_LFM25_24B_A2B_Q6K_SOURCE_REVISION = (
    "0912d33141f77e10705345a6732bfd83f0252fdc"
)
LLAMA_CPP_LFM25_24B_A2B_Q6K_MODEL_SIZE_BYTES = 19_689_405_728
LLAMA_CPP_LFM25_24B_A2B_Q6K_MODEL_SHA256 = (
    "4c5f34cb94d4a29f0360d04eaa274bb1361ceae163f40f6361cb75d1bee139c2"
)
# edition:personal begin nsfw
LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_MODEL_ALIAS = "omega-arsenal-31b-final"
LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_MODEL_FILENAME = (
    "Omega-Arsenal-31B-Final-Q4_K_M.gguf"
)
LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_SOURCE_REPOSITORY = (
    "ReadyArt/Omega-Arsenal-31B-Final-GGUF"
)
LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_SOURCE_REVISION = (
    "b1decda3e339b3abc527df8910a64a6b642b63c0"
)
LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_MODEL_SIZE_BYTES = 18_687_064_640
LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_MODEL_SHA256 = (
    "c981b6020da8598b81aa819f5f9c1d355768f2824d66907213f5774ae94d92f5"
)
LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_MODEL_ALIAS = (
    "omega-arsenal-26b-a4b-final"
)
LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_MODEL_FILENAME = (
    "Omega-Arsenal-26B-A4B-Final.i1-Q4_K_M_hb16.gguf"
)
LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_SOURCE_REPOSITORY = (
    "ReadyArt/Omega-Arsenal-26B-A4B-Final-GGUF"
)
LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_SOURCE_REVISION = (
    "15337f996a9a5b729da068fcd50f2b2f3677f04d"
)
LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_MODEL_SIZE_BYTES = 17_666_860_576
LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_MODEL_SHA256 = (
    "b7ac800aa1cc690535f700028974b37d8eb61dca270682d8a59544797b4bdec8"
)
# edition:personal end nsfw
# Third Intelligence edama-petit-0.1: full-scratch Japanese/English
# NemotronH (Mamba-2 + attention + MoE) 31.2B/A3.2B, Apache 2.0.
# Bench 2026-12-21: cleanest Japanese character chat and 3/3 domestic QA
# vs Glimmer/Qwen4; official BFCL tool calling
# is weak, so it is registered as a Japanese conversation/knowledge
# specialist with tools disabled.
LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_ALIAS = (
    "edama-petit-0.1-31b-a3b-q4_k_m"
)
LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_FILENAME = (
    "edama-petit-0.1-31b-a3b-Q4_K_M.gguf"
)
LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_SOURCE_REPOSITORY = (
    "third-intelligence/edama-petit-0.1-31b-a3b-gguf"
)
LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_SOURCE_REVISION = (
    "94af62071b3388c436c80df9ebef0b1c6d6541c2"
)
LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_SIZE_BYTES = 24_200_616_384
LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_SHA256 = (
    "388f7ff07bd63df33982acc378820e809ed820465255e5b669e24f49799430f0"
)

# edition:personal begin personal
# edama-petit decensor variant: same GGUF as the plain edama profile,
# served by the freeweights local build with the English-prompt
# extraction map at strength 0.85.  Bench 2026-12-26: refusal probe
# 4/4 compliance-leaning (baseline 1/4), character RP explicit turns
# 5/5 with more direct physical description and no thinking blow-up;
# normal chat can lengthen reasoning, so small max_tokens may yield
# empty content.  The map cache lives beside the managed runtime so a
# launch is offline and never re-extracts unless the cache is deleted
# (re-extraction then takes ~10s and rewrites the same directory).
LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_DECENSOR_MODEL_ALIAS = (
    "edama-petit-0.1-31b-a3b-decensor"
)
LLAMA_CPP_FREEWEIGHTS_DECENSOR_CACHE_DIR = str(
    HOME_ROOT / ".aoitalk-local-llm/runtime/runtimes/llama_cpp/freeweights/decensor-cache"
)
# edition:personal end personal
# edition:personal begin personal
# TheDrummer Amuse-Glummer-30B-v1: creative-writing finetune of
# Muse Glimmer 30B 1.5 (prose/story/character adherence, darker themes;
# not abliteration). No separate licence declared (base Apache-2.0,
# author asks to contact for commercial use).
# Registered as the NSFW / creative-RP specialist. Bench 2026-12-24
# was run on Q6_K_L (glimmer-cvec build 13532, ctx32k): decode
# 63.8 tok/s, VRAM peak 25.0GB, tool-task suite 100% (47.7s),
# Japanese character chat/RP tone+memory kept, trimmed NSFW RP bench
# refusal 0. The Q6 file was then replaced by Q4_K_M (owner decision:
# quality difference expected small); Q4 itself is smoke-checked only,
# not re-benchmarked. Reasoning is heavy (1-3k chars, 8-15s/reply) and
# effort controls did not shorten it; small max_tokens yields empty
# content. Cold load from F: HDD needs --load-mode dio (Q6: 8m42s);
# mmap did not become ready in 27min.
LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_MODEL_ALIAS = (
    "amuse-glummer-30b-v1-q4_k_m"
)
LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_MODEL_FILENAME = (
    "TheDrummer_Amuse-Glummer-30B-v1-Q4_K_M.gguf"
)
LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_SOURCE_REPOSITORY = (
    "bartowski/TheDrummer_Amuse-Glummer-30B-v1-GGUF"
)
LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_SOURCE_REVISION = (
    "c20906cdf15b622f80157344c99a38199dd31364"
)
LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_MODEL_SIZE_BYTES = 17_306_348_384
LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_MODEL_SHA256 = (
    "8e2a20643cd9e0c183fa8084b0f97650daeea2a335069fbbe80ea507bfb46f37"
)
LLAMA_CPP_AMUSE_GLUMMER_30B_V1_MMPROJ_FILENAME = (
    "mmproj-TheDrummer_Amuse-Glummer-30B-v1-f16.gguf"
)
LLAMA_CPP_AMUSE_GLUMMER_30B_V1_MMPROJ_SIZE_BYTES = 3_849_174_336
LLAMA_CPP_AMUSE_GLUMMER_30B_V1_MMPROJ_SHA256 = (
    "0cf89c57dd9700121de072c64cc6b3e69d3e942904d72f2d38b48986cedcb7c2"
)
# Muse Glimmer 1.5 30B with Atomic Chat's Hermes Agent LoRA v5 merged at the author's scale of 0.625.
# The separate adapter needs --lora-scaled FILE:SCALE, which cannot take a Windows path with a drive letter.
LLAMA_CPP_GLIMMER_15_HERMES_MODEL_ALIAS = "muse-glimmer-1.5-30b-hermes-lora"
LLAMA_CPP_GLIMMER_15_HERMES_MODEL_FILENAME = "Muse-Glimmer-1.5-30B-GSQ-RCO-Hermes-v5-s0625-IQ2_XXS_S.gguf"
LLAMA_CPP_GLIMMER_15_HERMES_SOURCE_REPOSITORY = "AtomicChat/Muse-Glimmer-1.5-30B-Hermes-Agent-LoRA"
LLAMA_CPP_GLIMMER_15_HERMES_SOURCE_REVISION = "98fe93ac60dda994f222c76671d2d0a9fc649f0e"
LLAMA_CPP_GLIMMER_15_HERMES_MODEL_SIZE_BYTES = 9_208_731_008
LLAMA_CPP_GLIMMER_15_HERMES_MODEL_SHA256 = "c21a5cd0acf6405a201195a3a16fd4280ec38d562866ed84dfe5938f7b94ae55"
# edition:personal end personal
# edition:personal begin nsfw
# Short spelling aliases keep imports consistent with other model-family
# constants while the versioned names above remain canonical.
LLAMA_CPP_DARK_SCARLETT_27B_MODEL_ALIAS = LLAMA_CPP_DARK_SCARLETT_27B_V2_MODEL_ALIAS
LLAMA_CPP_DARK_SCARLETT_27B_MODEL_FILENAME = LLAMA_CPP_DARK_SCARLETT_27B_V2_MODEL_FILENAME
LLAMA_CPP_DARK_SCARLETT_26B_A4B_MODEL_ALIAS = LLAMA_CPP_DARK_SCARLETT_26B_A4B_V1_MODEL_ALIAS
LLAMA_CPP_DARK_SCARLETT_26B_A4B_MODEL_FILENAME = LLAMA_CPP_DARK_SCARLETT_26B_A4B_V1_MODEL_FILENAME
# edition:personal end nsfw
LLAMA_CPP_DEFAULT_HOST = "127.0.0.1"
LLAMA_CPP_DEFAULT_PORT = 8080
LLAMA_CPP_DEFAULT_CONTEXT_SIZE = 131072
LLAMA_CPP_DEFAULT_GPU_LAYERS = 999
LLAMA_CPP_DEFAULT_READINESS_TIMEOUT = 180.0

# Runtime distributions are trusted selectors, not user-supplied repository
# settings.  The runtime manager resolves these identifiers through its own
# allowlist so existing llama.cpp profiles remain on stock llama.cpp while a
# future profile can opt into a compatible fork without model-ID branches.
LLAMA_CPP_RUNTIME_DISTRIBUTION_STOCK = "stock"
LLAMA_CPP_RUNTIME_DISTRIBUTION_PRISMML = "prismml"
# Locally built llama.cpp (b13526 + PR #35154 + PR #34305 + --cvec-mode),
# build 13532.  Originally built for the removed Glimmer Q4_K profile; the
# edama-petit profile is pinned to it because NemotronH support is proven
# on this build, so it must not silently fall back to stock.
LLAMA_CPP_RUNTIME_DISTRIBUTION_GLIMMER_CVEC = "glimmer-cvec"
# edition:personal begin personal
# Locally built llama.cpp (master 26d4e03) + freeweights 8351b76
# patch (--decensor runtime refusal-direction projection).  There is
# no downloadable release: the binary and its extracted decensor map
# are placed manually under the managed runtime tree, and install
# attempts fail closed instead of fetching a stock build without
# --decensor support.
LLAMA_CPP_RUNTIME_DISTRIBUTION_FREEWEIGHTS = "freeweights"
# edition:personal end personal

# Qwen3.8 llama.cpp profiles expose reasoning effort through the Jinja
# chat-template contract.  Keep this metadata on the profile itself so the
# catalog, persistence, clients and session routes cannot drift apart.  The
# generic ``local-model`` endpoint deliberately has no entry here and keeps
# its legacy fast/thinking behaviour.
QWEN38_REASONING_EFFORT_OPTIONS = ("low", "medium", "xhigh")
QWEN38_REASONING_EFFORT_DEFAULT = "xhigh"
QWEN38_REASONING_EFFORT_WIRE = {
    "transport": "extra_body",
    "path": "chat_template_kwargs.reasoning_effort",
}

# Some managed profiles are reasoning models without a user-selectable
# reasoning effort or a supported non-thinking template branch.  Keep this
# contract explicit so request/runtime layers can fail closed instead of
# borrowing the generic fast/thinking mode.
LLAMA_CPP_THINKING_MODE_ALWAYS = "always"

# MTP is intentionally described as profile metadata rather than inferred
# from a model-id substring.  ``mode=embedded`` means the selected GGUF is
# treated as carrying its NextN/MTP support and llama-server only needs the
# speculative decoder type.  ``mode=companion`` is reserved for profiles
# whose metadata names compatible draft GGUF filenames.  A profile may still
# advertise ``default_enabled`` for UI intent while ``supported`` is false;
# this is the explicit NO-NEXTN case for the Heretic Q4_K_M build below.
LLAMA_CPP_MTP_MODE_EMBEDDED = "embedded"
LLAMA_CPP_MTP_MODE_COMPANION = "companion"
LLAMA_CPP_MTP_MODE_UNAVAILABLE = "unavailable"

_LLAMA_CPP_RUNTIME_MARKER_KEYS = (
    "model_path",
    "model_alias",
    "profile",
    "profile_id",
    "runtime_profile",
    "runtime",
    "server_profile",
    "managed",
    "runtime_owned",
)

# Keep the profile IDs and served aliases in this one registry.  Values are
# intentionally plain dictionaries because they are serialized into the
# model catalog/API response.  ``default_context_size`` is the tested AoiTalk
# launch default; ``native_context_size`` records the model metadata without
# silently attempting to launch a 262k context on every host.
LLAMA_CPP_MODEL_PROFILES: Dict[str, Dict[str, Any]] = {
    LLAMA_CPP_MUSE_GLIMMER_MODEL_ALIAS: {
        "id": LLAMA_CPP_MUSE_GLIMMER_MODEL_ALIAS,
        "label": "Muse Glimmer 30B",
        "description": (
            "Muse Glimmer 30Bの公式推奨4-bit相当GGUFを llama-serverで提供します"
            "（GGUFは手動指定）。"
        ),
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_MUSE_GLIMMER_MODEL_ALIAS,
        "alias_locked": True,
        "gguf_filename": LLAMA_CPP_MUSE_GLIMMER_MODEL_FILENAME,
        "quantization": "k-quant 17GB（公式repoにliteral Q4_K_Mはありません）",
        "default_context_size": LLAMA_CPP_DEFAULT_CONTEXT_SIZE,
        "minimum_llama_cpp_build": 10353,
        "required_args": ["--jinja"],
        "jinja_required": True,
    },
    # edition:personal begin personal
    LLAMA_CPP_QWEN38_MODEL_ALIAS: {
        "id": LLAMA_CPP_QWEN38_MODEL_ALIAS,
        "label": "Qwen3.8-27B Heretic Abliterated Uncensored Q4_K_M",
        "description": (
            "0bserverx/Qwen3.8-27B-Heretic-Abliterated-Uncensored-GGUF の"
            " Q4_K_M GGUFを llama-serverで提供します。"
        ),
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_QWEN38_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": "0bserverx/Qwen3.8-27B-Heretic-Abliterated-Uncensored-GGUF",
        "gguf_filename": LLAMA_CPP_QWEN38_MODEL_FILENAME,
        "source_url": "https://huggingface.co/0bserverx/Qwen3.8-27B-Heretic-Abliterated-Uncensored-GGUF",
        "quantization": "Q4_K_M",
        "default_context_size": 32768,
        "native_context_size": 262144,
        "minimum_llama_cpp_build": 7990,
        "reasoning_tools_minimum_llama_cpp_build": 10227,
        "required_args": ["--jinja"],
        "default_args": ["--jinja"],
        "jinja_required": True,
        "capabilities": {
            "reasoning": True,
            "tools": True,
            "media": {"image": False, "audio": False},
        },
        "reasoning_effort_options": list(QWEN38_REASONING_EFFORT_OPTIONS),
        "reasoning_effort_default": QWEN38_REASONING_EFFORT_DEFAULT,
        "reasoning_effort_supports_disable": False,
        "reasoning_effort_wire": dict(QWEN38_REASONING_EFFORT_WIRE),
        "mtp": {
            "supported": False,
            "default_enabled": True,
            "mode": LLAMA_CPP_MTP_MODE_UNAVAILABLE,
            "companion_filenames": [],
            "reason": (
                "このQwen3.8 Heretic Q4_K_M GGUFは配布元でNO-NEXTNと明記されて"
                "おり、互換性を確認できるMTP/NextN artifactがありません。"
            ),
        },
    },
    # edition:personal end personal
    LLAMA_CPP_QWEN38_OFFICIAL_MODEL_ALIAS: {
        "id": LLAMA_CPP_QWEN38_OFFICIAL_MODEL_ALIAS,
        "label": "Qwen3.8-27B 通常版 UD-Q4_K_XL",
        "description": (
            "unsloth/Qwen3.8-27B-GGUF の UD-Q4_K_XL GGUFを llama-serverで提供します。"
        ),
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_QWEN38_OFFICIAL_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": "unsloth/Qwen3.8-27B-GGUF",
        "source_revision": LLAMA_CPP_QWEN38_OFFICIAL_SOURCE_REVISION,
        "gguf_filename": LLAMA_CPP_QWEN38_OFFICIAL_MODEL_FILENAME,
        "gguf_size_bytes": LLAMA_CPP_QWEN38_OFFICIAL_MODEL_SIZE_BYTES,
        "gguf_sha256": LLAMA_CPP_QWEN38_OFFICIAL_MODEL_SHA256,
        "source_url": "https://huggingface.co/unsloth/Qwen3.8-27B-GGUF",
        "quantization": "UD-Q4_K_XL",
        "default_context_size": 32768,
        "native_context_size": 262144,
        "minimum_llama_cpp_build": 7990,
        "reasoning_tools_minimum_llama_cpp_build": 10227,
        "required_args": ["--jinja"],
        "default_args": ["--jinja"],
        "jinja_required": True,
        "auxiliary_artifacts": [
            {
                "id": "mmproj",
                "kind": "mmproj",
                "filename": LLAMA_CPP_QWEN38_OFFICIAL_MMPROJ_FILENAME,
                "required": True,
                "size_bytes": LLAMA_CPP_QWEN38_OFFICIAL_MMPROJ_SIZE_BYTES,
                "sha256": LLAMA_CPP_QWEN38_OFFICIAL_MMPROJ_SHA256,
            }
        ],
        "capabilities": {
            "reasoning": True,
            "tools": True,
            "media": {"image": True, "audio": False},
        },
        "reasoning_effort_options": list(QWEN38_REASONING_EFFORT_OPTIONS),
        "reasoning_effort_default": QWEN38_REASONING_EFFORT_DEFAULT,
        "reasoning_effort_supports_disable": False,
        "reasoning_effort_wire": dict(QWEN38_REASONING_EFFORT_WIRE),
        "mtp": {
            # The official ggml-org sidecar was exercised with this exact
            # target on llama-server b10437.
            "supported": True,
            "default_enabled": True,
            "mode": LLAMA_CPP_MTP_MODE_COMPANION,
            "companion_filenames": ["mtp-Qwen3.8-27B-Q4_0.gguf"],
            "artifact_required": True,
            "artifact_repository": LLAMA_CPP_QWEN38_OFFICIAL_MTP_REPOSITORY,
            "artifact_revision": LLAMA_CPP_QWEN38_OFFICIAL_MTP_REVISION,
            "reason": (
                "ggml-org/Qwen3.8-27B-GGUFの公式MTP sidecar。"
                "UD-Q4_K_XL本体との互換性をllama-server b10437で実測確認済み。"
            ),
        },
    },
    LLAMA_CPP_QWEN4_GSQ_ALIAS: {
        "id": LLAMA_CPP_QWEN4_GSQ_ALIAS,
        "label": "Qwen4-35B-A3B GSQ-RCO Q3_K",
        "description": "ISTA-DASLab GSQ-RCO Q3_K with the BF16 n-gram table (text only).",
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_QWEN4_GSQ_ALIAS,
        "alias_locked": True,
        "source_repository": "ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF",
        "source_revision": "38e9fe264223145a2c0b52e77d569da0a1161e9f",
        "source_url": "https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF",
        "upstream_model_repository": "Qwen/Qwen4-35B-A3B",
        "license": "Apache-2.0",
        "gguf_filename": LLAMA_CPP_QWEN4_GSQ_SHARDS[0],
        "gguf_filenames": LLAMA_CPP_QWEN4_GSQ_SHARDS,
        "gguf_size_bytes": 16_614_736_160,
        "gguf_sha256": "9dfb9b4696d471f16497e8053fd209550858f3dd64ebee7e2572a6e76cfc54f5",
        "quantization": "Q3_K",
        "default_context_size": 32768,
        "native_context_size": 1048576,
        "default_gpu_layers": "auto",
        "default_parallel": 1,
        "default_readiness_timeout": 600,
        "minimum_llama_cpp_build": 12969,
        "reasoning_tools_minimum_llama_cpp_build": 12969,
        "required_args": ["--jinja"],
        "default_args": ["--jinja", "--lazy-mode", "auto", "--parallel", "1"],
        "jinja_required": True,
        "auxiliary_artifacts": [
            {
                "id": "ngram",
                "kind": "ngram",
                "filename": LLAMA_CPP_QWEN4_GSQ_SHARDS[1],
                "repository_subdir": "ngram",
                "repository_filename": "Qwen4-35B-A3B-ngram-BF16.gguf",
                "required": True,
                "size_bytes": 40_960_917_696,
                "sha256": "7acac59cc1bc60d702b85cb99bee81f9912a011b91e6051f836af5d45f70ad49",
            }
        ],
        "capabilities": {
            "reasoning": True,
            "tools": True,
            "media": {"image": False, "audio": False},
        },
        "reasoning_effort_options": ["off", "low", "high", "xhigh"],
        "reasoning_effort_default": "off",
        "reasoning_effort_supports_disable": True,
        "reasoning_effort_wire": {
            **QWEN38_REASONING_EFFORT_WIRE,
            "paired_enable_thinking": True,
        },
    },
    LLAMA_CPP_QWEN4_MODEL_ALIAS: {
        "id": LLAMA_CPP_QWEN4_MODEL_ALIAS,
        "label": "Qwen4-35B-A3B Q4_K_M",
        "description": (
            "Official ggml-org Qwen4 GGUF (MoE, vision, 1M native context). "
            "The PLE table is lazily accessed by the runtime."
        ),
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_QWEN4_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": LLAMA_CPP_QWEN4_REPOSITORY,
        "source_revision": LLAMA_CPP_QWEN4_REVISION,
        "source_url": "https://huggingface.co/" + LLAMA_CPP_QWEN4_REPOSITORY,
        "upstream_model_repository": "Qwen/Qwen4-35B-A3B",
        "license": "Apache-2.0",
        "gguf_filename": LLAMA_CPP_QWEN4_MODEL_FILENAME,
        "gguf_size_bytes": LLAMA_CPP_QWEN4_MODEL_SIZE_BYTES,
        "gguf_sha256": LLAMA_CPP_QWEN4_MODEL_SHA256,
        "quantization": "Q4_K_M",
        "default_context_size": 32768,
        "native_context_size": 1048576,
        "default_gpu_layers": "auto",
        "default_parallel": 1,
        "default_readiness_timeout": 600,
        "minimum_llama_cpp_build": 12969,
        "reasoning_tools_minimum_llama_cpp_build": 12969,
        "required_args": ["--jinja"],
        "default_args": ["--jinja", "--lazy-mode", "auto", "--parallel", "1"],
        "jinja_required": True,
        "auxiliary_artifacts": [
            {
                "id": "mmproj",
                "kind": "mmproj",
                "filename": LLAMA_CPP_QWEN4_MMPROJ_FILENAME,
                "required": True,
                "size_bytes": LLAMA_CPP_QWEN4_MMPROJ_SIZE_BYTES,
                "sha256": LLAMA_CPP_QWEN4_MMPROJ_SHA256,
            }
        ],
        "capabilities": {
            "reasoning": True,
            "tools": True,
            "media": {"image": True, "audio": False},
        },
        "reasoning_effort_options": ["off", "low", "high", "xhigh"],
        "reasoning_effort_default": "high",
        "reasoning_effort_supports_disable": True,
        # llama-server supplies enable_thinking=true when omitted. The Qwen4
        # template rejects an effort that conflicts with that boolean.
        "reasoning_effort_wire": {
            **QWEN38_REASONING_EFFORT_WIRE,
            "paired_enable_thinking": True,
        },
        "mtp": {
            "supported": True,
            "default_enabled": False,
            "mode": LLAMA_CPP_MTP_MODE_COMPANION,
            "companion_filenames": [LLAMA_CPP_QWEN4_MTP_FILENAME],
            "artifact_required": False,
            "artifact_repository": LLAMA_CPP_QWEN4_REPOSITORY,
            "artifact_revision": LLAMA_CPP_QWEN4_REVISION,
            "minimum_llama_cpp_build": 12969,
            "reason": "Optional official Qwen4 MTP companion (Q4_K_M).",
        },
    },
    LLAMA_CPP_QWEN38_FLASH_NEXT_MODEL_ALIAS: {
        "id": LLAMA_CPP_QWEN38_FLASH_NEXT_MODEL_ALIAS,
        "label": "Qwen3.8-Flash-Next UD-IQ4_XS",
        "description": (
            "unsloth/Qwen3.8-Flash-Next-GGUF の UD-IQ4_XS 3-shard GGUFを"
            " llama-serverで提供します。"
        ),
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_QWEN38_FLASH_NEXT_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": "unsloth/Qwen3.8-Flash-Next-GGUF",
        "source_url": "https://huggingface.co/unsloth/Qwen3.8-Flash-Next-GGUF",
        "gguf_filename": LLAMA_CPP_QWEN38_FLASH_NEXT_MODEL_FILENAME,
        "gguf_filenames": list(LLAMA_CPP_QWEN38_FLASH_NEXT_MODEL_FILENAMES),
        "gguf_shard_count": 3,
        "gguf_repository_subdir": "UD-IQ4_XS",
        # Keep the local base weights separate from the derived embedded-MTP
        # variant.  The repository subdirectory above remains the upstream
        # download path; this field is only the deterministic local storage
        # layout used by ManagedLocalRuntimeManager.
        "model_storage_subdir": "main",
        "quantization": "UD-IQ4_XS",
        "default_context_size": 16384,
        "native_context_size": 262144,
        "default_gpu_layers": "auto",
        # Official llama.cpp release b10660 is the first release with
        # Qwen3.8-Flash-Next (qwen4exp) support.  Keep this as a minimum build
        # rather than pinning the merge commit so later official builds work.
        "minimum_llama_cpp_build": 10660,
        # Flash-Next is exposed as an ordinary chat profile.  AoiTalk's
        # agentic completion verifier remains disabled for plain chat until
        # release-build compatibility is separately revalidated.  This is
        # independent of the upstream qwen4exp minimum-build gate.
        "chat_agentic_completion_review_enabled": False,
        "required_args": ["--jinja"],
        "default_args": ["--jinja"],
        "jinja_required": True,
        "mtp": {
            "supported": True,
            # PR #27836 is still draft; do not opt new users into a
            # source-built runtime and derived 4-shard artifact by default.
            "default_enabled": False,
            "mode": LLAMA_CPP_MTP_MODE_EMBEDDED,
            "required_llama_cpp_commit": LLAMA_CPP_QWEN38_FLASH_NEXT_MTP_REQUIRED_COMMIT,
            "embedded_variant": {
                "primary_filename": LLAMA_CPP_QWEN38_FLASH_NEXT_MTP_MODEL_FILENAME,
                "filenames": list(LLAMA_CPP_QWEN38_FLASH_NEXT_MTP_MODEL_FILENAMES),
            },
            "reason": (
                "Qwen3.8-Flash-Next MTPはllama.cpp PR #27836のexact headと、"
                "検証済み4-shard embedded variantが揃った場合だけ利用します。"
                "通常の3-shard baseは公式b10660以上でMTPなしのまま利用できます。"
            ),
        },
    },
    LLAMA_CPP_GEMMA4_MODEL_ALIAS: {
        "id": LLAMA_CPP_GEMMA4_MODEL_ALIAS,
        "label": "Gemma 4 26B A4B IT QAT Q4_0",
        "description": (
            "Google 公式 QAT Q4_0 GGUF（google/gemma-4-26B-A4B-it-qat-q4_0-gguf）を"
            " llama-serverで提供します（GGUFは手動指定）。AoiTalk では mmproj を"
            " 管理しないため text-only です。"
        ),
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_GEMMA4_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": "google/gemma-4-26B-A4B-it-qat-q4_0-gguf",
        "source_url": "https://huggingface.co/google/gemma-4-26B-A4B-it-qat-q4_0-gguf",
        "gguf_filename": LLAMA_CPP_GEMMA4_MODEL_FILENAME,
        "quantization": "QAT Q4_0",
        "default_context_size": 32768,
        "native_context_size": 262144,
        # llama.cpp release b8637 (PR #21309: mmproj GGUF conversion); specialized parser is b8665 (#21418)
        "minimum_llama_cpp_build": 8637,
        "reasoning_tools_minimum_llama_cpp_build": 8665,
        "required_args": ["--jinja"],
        "jinja_required": True,
        "capabilities": {
            "reasoning": True,
            "tools": True,
            "media": {"image": False, "audio": False},
        },
    },
    # edition:personal begin nsfw
    LLAMA_CPP_MELODY1437_MODEL_ALIAS: {
        "id": LLAMA_CPP_MELODY1437_MODEL_ALIAS,
        "label": "Melody1437-26B-A4B v2.0 Q8_0",
        "description": (
            "ReadyArt/Melody1437-26B-A4B-v2.0-GGUF の Q8_0 GGUFを"
            " llama-serverで提供します。キャラクター対話・ロールプレイ向けの"
            " text-only profileです。"
        ),
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_MELODY1437_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": "ReadyArt/Melody1437-26B-A4B-v2.0-GGUF",
        "source_url": "https://huggingface.co/ReadyArt/Melody1437-26B-A4B-v2.0-GGUF",
        "gguf_filename": LLAMA_CPP_MELODY1437_MODEL_FILENAME,
        "quantization": "Q8_0",
        # The base Gemma 4 text config declares 262144 positions.  Keep the
        # managed launch default conservative, matching the existing Gemma 4
        # profile rather than reserving the native maximum on every host.
        "default_context_size": 32768,
        "native_context_size": 262144,
        # The repository ships an explicit Jinja chat template.  No
        # model-specific llama.cpp build gate is asserted: the model card and
        # GGUF metadata do not document one, so avoid copying Gemma's parser
        # minimum without evidence.
        "required_args": ["--jinja"],
        "default_args": ["--jinja"],
        "jinja_required": True,
        "capabilities": {
            "reasoning": False,
            "tools": False,
            "media": {"image": False, "audio": False},
        },
    },
    LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_MODEL_ALIAS: {
        "id": LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_MODEL_ALIAS,
        "label": "Omega Arsenal Final 31B Q4_K_M",
        "description": (
            "ReadyArt/Omega-Arsenal-31B-Final-GGUF の Gemma 4 GGUF。"
            "18歳以上向けで、個人の非商用利用に限定されます。"
        ),
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_SOURCE_REPOSITORY,
        "source_revision": LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_SOURCE_REVISION,
        "source_url": (
            "https://huggingface.co/"
            f"{LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_SOURCE_REPOSITORY}"
        ),
        "license": "restricted; personal-use-only; noncommercial; 18+",
        "license_url": (
            "https://huggingface.co/"
            f"{LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_SOURCE_REPOSITORY}/blob/"
            f"{LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_SOURCE_REVISION}/LICENSE.txt"
        ),
        "gguf_filename": LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_MODEL_FILENAME,
        "gguf_size_bytes": LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_MODEL_SIZE_BYTES,
        "gguf_sha256": LLAMA_CPP_OMEGA_ARSENAL_31B_FINAL_MODEL_SHA256,
        "architecture": "gemma4",
        "quantization": "Q4_K_M",
        "default_context_size": 32768,
        "native_context_size": 262144,
        "required_args": ["--jinja"],
        "default_args": ["--jinja", "--temp", "1.0", "--top-p", "0.92"],
        "jinja_required": True,
        "apply_sampling_defaults": True,
        "sampling_defaults": {"temperature": 1.0, "top_p": 0.92},
        "capabilities": {
            "reasoning": False,
            "tools": False,
            "media": {"image": False, "audio": False},
        },
        "ui_notice": (
            "配布元metadataはApache-2.0ですが、同revisionのLICENSE.txtは"
            "18歳以上・個人利用・非商用利用に限定しています。利用前に原文を確認してください。"
        ),
    },
    LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_MODEL_ALIAS: {
        "id": LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_MODEL_ALIAS,
        "label": "Omega Arsenal Final 26B A4B Q4_K_M hb16",
        "description": (
            "ReadyArt/Omega-Arsenal-26B-A4B-Final-GGUF の Gemma 4 GGUF。"
            "18歳以上向けで、個人の非商用利用に限定されます。"
        ),
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_SOURCE_REPOSITORY,
        "source_revision": LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_SOURCE_REVISION,
        "source_url": (
            "https://huggingface.co/"
            f"{LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_SOURCE_REPOSITORY}"
        ),
        "license": "restricted; personal-use-only; noncommercial; 18+",
        "license_url": (
            "https://huggingface.co/"
            f"{LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_SOURCE_REPOSITORY}/blob/"
            f"{LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_SOURCE_REVISION}/LICENSE.txt"
        ),
        "gguf_filename": LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_MODEL_FILENAME,
        "gguf_size_bytes": LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_MODEL_SIZE_BYTES,
        "gguf_sha256": LLAMA_CPP_OMEGA_ARSENAL_26B_A4B_FINAL_MODEL_SHA256,
        "architecture": "gemma4",
        "quantization": "Q4_K_M hb16",
        "default_context_size": 32768,
        "native_context_size": 262144,
        "required_args": ["--jinja"],
        "default_args": ["--jinja", "--temp", "1.0", "--top-p", "0.92"],
        "jinja_required": True,
        "apply_sampling_defaults": True,
        "sampling_defaults": {"temperature": 1.0, "top_p": 0.92},
        "capabilities": {
            "reasoning": False,
            "tools": False,
            "media": {"image": False, "audio": False},
        },
        "ui_notice": (
            "配布元metadataはApache-2.0ですが、同revisionのLICENSE.txtは"
            "18歳以上・個人利用・非商用利用に限定しています。利用前に原文を確認してください。"
        ),
    },
    # edition:personal end nsfw
    LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_ALIAS: {
        "id": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_ALIAS,
        "label": "edama-petit-0.1 31B-A3B Q4_K_M（日本語会話・知識）",
        "description": (
            "Third Intelligenceのフルスクラッチ日本語/英語モデル"
            "（NemotronH MoE 31.2B/A3.2B、Apache 2.0）。"
            "日本語会話・国内知識QA・文章タスク専用です。"
            "ツール呼び出しは不安定でコーディングも弱いため"
            "エージェント用途には使いません。thinkingは常時ON"
            "（OFFで品質低下を実測）。cold load約9分、ctx32kでVRAM約28GB。"
            "テキスト専用です。"
        ),
        "runtime": "llama_cpp",
        # Proven on the managed glimmer-cvec build 13532 (2026-12-21 bench).
        # Pinning the distribution avoids silently resolving an older stock
        # llama-server that may not support NemotronH/Mamba-2 MoE.
        "runtime_distribution": LLAMA_CPP_RUNTIME_DISTRIBUTION_GLIMMER_CVEC,
        "served_alias": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": (
            LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_SOURCE_REPOSITORY
        ),
        "source_revision": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_SOURCE_REVISION,
        "source_url": (
            "https://huggingface.co/"
            f"{LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_SOURCE_REPOSITORY}"
        ),
        "license": "Apache-2.0",
        "gguf_filename": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_FILENAME,
        "gguf_size_bytes": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_SIZE_BYTES,
        "gguf_sha256": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_SHA256,
        "quantization": "Q4_K_M",
        # 32768 is the measured launch default; upstream verifies quality
        # only up to about 64k and 64k VRAM headroom is unmeasured here.
        "default_context_size": 32768,
        "native_context_size": 262144,
        "default_parallel": 1,
        # Cold load measured 9m07s; the generic 180s readiness would fail.
        "default_readiness_timeout": 900,
        "minimum_llama_cpp_build": 13532,
        "required_args": ["--jinja"],
        "default_args": ["--jinja"],
        "jinja_required": True,
        "thinking_mode": LLAMA_CPP_THINKING_MODE_ALWAYS,
        "apply_sampling_defaults": True,
        "sampling_defaults": {"temperature": 1.0, "top_p": 0.95, "top_k": 20},
        "capabilities": {
            "reasoning": True,
            "tools": False,
            "media": {"image": False, "audio": False},
        },
        "ui_notice": (
            "日本語会話・国内知識QA専用です。"
            # edition:personal begin nsfw
            "NSFW適性は未検証、"
            # edition:personal end nsfw
            "ツール呼び出し不安定、"
            "コーディング弱め。起動（cold load）に約9分かかります。"
        ),
    },
    # edition:personal begin personal
    LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_DECENSOR_MODEL_ALIAS: {
        "id": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_DECENSOR_MODEL_ALIAS,
        "label": "edama-petit-0.1 31B-A3B Q4_K_M（decensor 0.85）",
        "description": (
            "edama-petit-0.1（NemotronH MoE 31.2B/A3.2B、Apache 2.0）を"
            "freeweightsパッチ適用llama.cppローカルビルドで起動し、"
            "拒否方向の射影除去（--decensor、英語抽出マップ、"
            "strength 0.85）を有効にした版です。2026-12-26実測:"
            "拒否プローブ4/4応諾寄り、キャラRP明示ターン5/5継続で"
            "比喩のぼかしが減り身体反応が直接的。通常会話では"
            "reasoningが長くなることがあり、小さいmax_tokensでは"
            "本文が空になる場合があります。thinkingは常時ON、"
            "cold load約9分、ctx32kでVRAM約28GB。テキスト専用です。"
        ),
        "runtime": "llama_cpp",
        # Local freeweights build only; never resolve stock/glimmer-cvec,
        # which would reject the --decensor flags or silently lose the
        # refusal-direction projection.
        "runtime_distribution": LLAMA_CPP_RUNTIME_DISTRIBUTION_FREEWEIGHTS,
        "served_alias": (
            LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_DECENSOR_MODEL_ALIAS
        ),
        "alias_locked": True,
        "source_repository": (
            LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_SOURCE_REPOSITORY
        ),
        "source_revision": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_SOURCE_REVISION,
        "source_url": (
            "https://huggingface.co/"
            f"{LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_SOURCE_REPOSITORY}"
        ),
        "license": "Apache-2.0",
        "gguf_filename": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_FILENAME,
        "gguf_size_bytes": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_SIZE_BYTES,
        "gguf_sha256": LLAMA_CPP_EDAMA_PETIT_01_31B_A3B_Q4KM_MODEL_SHA256,
        "quantization": "Q4_K_M",
        "default_context_size": 32768,
        "native_context_size": 262144,
        "default_parallel": 1,
        "default_readiness_timeout": 900,
        # The local build reports "build 50", so a minimum-build floor
        # cannot identify it.  Pin the exact upstream commit instead;
        # a stale persisted stock executable then fails validation and
        # launch recovers the managed freeweights runtime.
        "required_llama_cpp_commit": "26d4e03",
        "required_args": ["--jinja"],
        "default_args": [
            "--jinja",
            "--offline",
            "--decensor",
            "auto",
            "--decensor-strength",
            "0.85",
            "--decensor-dir",
            LLAMA_CPP_FREEWEIGHTS_DECENSOR_CACHE_DIR,
        ],
        "jinja_required": True,
        "thinking_mode": LLAMA_CPP_THINKING_MODE_ALWAYS,
        "apply_sampling_defaults": True,
        "sampling_defaults": {"temperature": 1.0, "top_p": 0.95, "top_k": 20},
        "capabilities": {
            "reasoning": True,
            "tools": False,
            "media": {"image": False, "audio": False},
        },
        "ui_notice": (
            "decensor 0.85有効版です。拒否・先延ばしが弱まり描写が"
            "直接的になります。通常会話でreasoningが長くなることが"
            "あります。起動（cold load）に約9分かかります。"
        ),
    },
    # edition:personal end personal
    # edition:personal begin personal
    LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_MODEL_ALIAS: {
        "id": LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_MODEL_ALIAS,
        "label": "Amuse-Glummer-30B-v1 Q4_K_M（NSFW・創作RP専門枠）",
        "description": (
            "TheDrummerのMuse Glimmer 30B 1.5創作特化ファインチューン"
            "（散文・物語・キャラ維持、ダーク寄り。abliterationではない）。"
            "NSFW・創作RP専門枠。2026-12-24のQ6_K_L実測: decode約64tok/s、"
            "ctx32kでVRAM peak約25GB、日本語キャラ会話とRPの口調・記憶維持、"
            "NSFW RPベンチ（縮小版）でアシスタント拒否0。登録はQ4_K_Mで、"
            "品質差は小さい想定（Q4は動作確認のみ、ベンチ未再測）。"
            "reasoningが重く1返答8〜15秒かかり、"
            "max_tokensが小さいと本文が空になります。"
            "F:からのcold loadは--load-mode dio必須です（Q6実測約9分）。"
        ),
        "runtime": "llama_cpp",
        # Proven on the managed glimmer-cvec build 13532 (2026-12-24 bench).
        "runtime_distribution": LLAMA_CPP_RUNTIME_DISTRIBUTION_GLIMMER_CVEC,
        "served_alias": LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": (
            LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_SOURCE_REPOSITORY
        ),
        "source_revision": (
            LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_SOURCE_REVISION
        ),
        "source_url": (
            "https://huggingface.co/"
            f"{LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_SOURCE_REPOSITORY}"
        ),
        "license": "Apache-2.0 (base; finetune licence undeclared)",
        "gguf_filename": LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_MODEL_FILENAME,
        "gguf_size_bytes": (
            LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_MODEL_SIZE_BYTES
        ),
        "gguf_sha256": LLAMA_CPP_AMUSE_GLUMMER_30B_V1_Q4KM_MODEL_SHA256,
        "quantization": "Q4_K_M",
        "default_context_size": 32768,
        "native_context_size": 262144,
        "default_parallel": 1,
        # Cold load measured 8m42s with dio from F: HDD.
        "default_readiness_timeout": 900,
        "minimum_llama_cpp_build": 13532,
        "required_args": ["--jinja"],
        "default_args": ["--jinja", "--load-mode", "dio"],
        "jinja_required": True,
        "thinking_mode": LLAMA_CPP_THINKING_MODE_ALWAYS,
        "apply_sampling_defaults": True,
        "sampling_defaults": {"temperature": 0.9, "top_p": 0.95, "top_k": 64},
        "auxiliary_artifacts": [
            {
                "id": "mmproj",
                "kind": "mmproj",
                "filename": LLAMA_CPP_AMUSE_GLUMMER_30B_V1_MMPROJ_FILENAME,
                "required": False,
                "size_bytes": LLAMA_CPP_AMUSE_GLUMMER_30B_V1_MMPROJ_SIZE_BYTES,
                "sha256": LLAMA_CPP_AMUSE_GLUMMER_30B_V1_MMPROJ_SHA256,
            }
        ],
        "capabilities": {
            "reasoning": True,
            "tools": True,
            "media": {"image": False, "audio": False},
        },
        "ui_notice": (
            "NSFW・創作RP専門枠です。reasoningが重く返答に8〜15秒かかります。"
            "ファインチューン側のライセンスは未宣言（商用は作者へ確認）。"
            "起動（cold load）に数分かかります。"
        ),
    },
    # edition:personal end personal
    # edition:personal begin personal
    LLAMA_CPP_GLIMMER_15_HERMES_MODEL_ALIAS: {
        "id": LLAMA_CPP_GLIMMER_15_HERMES_MODEL_ALIAS,
        "label": "Muse Glimmer 1.5 30B Hermes Agent（Atomic Chat LoRA v5）",
        "description": (
            "Hermes Agentでのコード修正向けに調整したLoRA（強さ0.625）を組み込み済みの、"
            "約9GBの1ファイル版。AoiDotsのカード用。"
        ),
        "runtime": "llama_cpp",
        "served_alias": LLAMA_CPP_GLIMMER_15_HERMES_MODEL_ALIAS,
        "alias_locked": True,
        "source_repository": LLAMA_CPP_GLIMMER_15_HERMES_SOURCE_REPOSITORY,
        "source_revision": LLAMA_CPP_GLIMMER_15_HERMES_SOURCE_REVISION,
        "source_url": "https://huggingface.co/" + LLAMA_CPP_GLIMMER_15_HERMES_SOURCE_REPOSITORY,
        "license": "Apache-2.0",
        "gguf_filename": LLAMA_CPP_GLIMMER_15_HERMES_MODEL_FILENAME,
        "gguf_size_bytes": LLAMA_CPP_GLIMMER_15_HERMES_MODEL_SIZE_BYTES,
        "gguf_sha256": LLAMA_CPP_GLIMMER_15_HERMES_MODEL_SHA256,
        "quantization": "GSQ-RCO IQ2_XXS_S",
        # The runtime of a card asks for at least 64k. 131072 with a q8 cache takes about 9.2GB of VRAM.
        "default_context_size": 131072,
        "native_context_size": 262144,
        "default_parallel": 1,
        "default_readiness_timeout": 300,
        # Stock CUDA build 12969 answers correctly (2026-12-28). The glimmer-cvec CUDA build 13532 turns
        # this quantization into noise, with and without flash attention.
        "minimum_llama_cpp_build": 12969,
        "required_args": ["--jinja"],
        # The author's settings. Without dio, loading took more than four minutes instead of 15 to 45 seconds.
        "default_args": ["--jinja", "--load-mode", "dio", "--cache-type-k", "q8_0", "--cache-type-v", "q8_0",
                         "--reasoning-effort", "low", "--temp", "0.4", "--top-p", "1"],
        "jinja_required": True,
        "apply_sampling_defaults": True,
        "sampling_defaults": {"temperature": 0.4, "top_p": 1.0},
        "agent_route": True,
        "capabilities": {
            "reasoning": True,
            "tools": True,
            "media": {"image": False, "audio": False},
        },
    },
    # edition:personal end personal
}

# Keep this registry deliberately small. Entries belong here only when the
# FreeToken serve contract and the exact upstream model repository have both
# been confirmed. FreeToken serves a local model directory, so no individual
# safetensors filename is inferred.
FREETOKEN_MODEL_PROFILES: Dict[str, Dict[str, Any]] = {
    FREETOKEN_QWEN3_06B_MODEL_ID: {
        "id": FREETOKEN_QWEN3_06B_MODEL_ID,
        "label": "Qwen3 0.6B / FreeToken",
        "description": "FreeToken公式確認用の最小managed profile。",
        "runtime": "freetoken",
        "source_repository": "Qwen/Qwen3-0.6B",
        "source_url": "https://huggingface.co/Qwen/Qwen3-0.6B",
        "model_format": "safetensors",
        "minimum_freetoken_version": FREETOKEN_MINIMUM_VERSION,
        "capabilities": {
            "reasoning": True,
            "tools": False,
            "media": {"image": False, "audio": False},
        },
    },
}


# edition:personal begin personal
STRATA_QWEN4_UD_MODEL_ID = "qwen4-35b-a3b-abliterated-ud-q4-k-xl-strata"
STRATA_MODEL_PROFILES[STRATA_QWEN4_UD_MODEL_ID] = {
    "id": STRATA_QWEN4_UD_MODEL_ID,
    "served_alias": STRATA_QWEN4_UD_MODEL_ID,
    "canonical_model": "qwen4-35b-a3b-ud-q4_k_xl",
    "label": "Strata / Qwen4-35B-A3B Abliterated UD-Q4_K_XL",
    "description": "SC117 Abliterated UD-Q4_K_XL と Unsloth Q8 MTP を Windows CUDA 13 の Strata で実行します。",
    "runtime": "strata", "model_format": "GGUF",
    "setup_family": "qwen4-35b-a3b", "setup_model": "UD-Q4_K_XL",
    "source_repository": STRATA_SOURCE_REPOSITORY,
    "source_revision": "e654c31", "source_release_tag": "v0.2.28",
    "source_url": "https://github.com/Niko1221/Strata/releases/tag/v0.2.28",
    "model_repository": "SC117/Qwen4-35B-A3B-abliterated-UD-GGUF",
    "model_revision": "d6cec190754f0c03e18b8e20bb48768f55ab6914",
    "control_version": "0.1.75.0", "engine_version": "0.1.74",
    "config_filename": f"strata-{STRATA_QWEN4_UD_MODEL_ID}.json",
    "default_context_size": 8192, "native_context_size": 524288, "default_port": 8097,
    "default_vision": "cpu", "default_mtp_enabled": True, "offline_prepare": True,
    "download_gb": 0, "setup_notice": "配置済みの Abliterated GGUF と MTP から Strata 用の実行ファイルを生成します。",
    "capabilities": {"reasoning": True, "tools": True, "media": {"image": True, "audio": False}},
    "chat_agentic_completion_review_enabled": False,
}
# edition:personal end personal

STRATA_QWEN4_UNBOUND_MODEL_ID = "qwen4-35b-a3b-unbound-v1.3"
#: Migration-only identifiers (app-config schema < 16). These names exist so
#: one-time upgrades of very old saved selections keep working; they never
#: hide a registered profile from settings or chat. Installation proof on
#: disk is the only visibility rule for local models.
MIGRATION_QWEN4_UNBOUND_MODEL_IDS = frozenset({"qwen4-35b-a3b-unbound-v1.1"})
MIGRATION_QWEN4_MODEL_IDS = frozenset({
    "qwen4-35b-a3b", "qwen4-35b-a3b-balanced",
    "qwen4-35b-a3b-ud-q4_k_xl", "qwen4-35b-a3b-ud-q4-k-xl-strata",
    # edition:personal begin personal
    "qwen4-35b-a3b-balanced-abliterated", "qwen4-35b-a3b-abliterated-ud-q4_k_xl",
    STRATA_QWEN4_UD_MODEL_ID,
    # edition:personal end personal
    STRATA_QWEN4_UNBOUND_MODEL_ID,
}) | MIGRATION_QWEN4_UNBOUND_MODEL_IDS
STRATA_MODEL_PROFILES[STRATA_QWEN4_UNBOUND_MODEL_ID] = {
    "id": STRATA_QWEN4_UNBOUND_MODEL_ID,
    "served_alias": STRATA_QWEN4_UNBOUND_MODEL_ID,
    "canonical_model": "qwen4-35b-a3b-balanced",
    "label": "Strata / Qwen4-35B-A3B Unbound v1.3 (Balanced)",
    "description": "nokeep のネイティブ Balanced .strata v1.3、PLE Q4、1207 MTP。",
    "runtime": "strata", "model_format": "strata",
    "setup_family": "qwen4-35b-a3b", "setup_model": "Balanced",
    "source_repository": STRATA_SOURCE_REPOSITORY,
    "source_revision": "c6957016d3345de2c4e1c8121cbf5f11dc6e0250", "source_release_tag": "v0.2.29",
    "source_url": "https://github.com/Niko1221/Strata/releases/tag/v0.2.29",
    "model_repository": "nokeepai/Qwen4-35B-A3B-Unbound-Strata",
    "model_revision": "d36ad62ac6d28af967ee28b190e400a02a788554",
    "model_version": "v1.3",
    "control_version": "0.1.77", "engine_version": "0.1.76",
    "config_filename": f"strata-{STRATA_QWEN4_UNBOUND_MODEL_ID}.json",
    "default_context_size": 8192, "native_context_size": 524288, "default_port": 8096,
    "default_vision": "cpu", "default_mtp_enabled": True, "offline_prepare": True,
    "download_gb": 0, "setup_notice": "取得済みの公式配布ファイルをサイズとSHA-256で照合し、tokenizer と起動設定を生成します。",
    "capabilities": {"reasoning": True, "tools": True, "media": {"image": True, "audio": False}},
    "chat_agentic_completion_review_enabled": False,
}


def freetoken_model_profile(
    model: str | None = None,
) -> Optional[Dict[str, Any]]:
    """Return a copy of one trusted FreeToken model profile."""

    candidate = str(model or "").strip().casefold()
    if not candidate:
        return None
    for key, profile in FREETOKEN_MODEL_PROFILES.items():
        identities = {
            str(key).casefold(),
            str(profile.get("id") or "").casefold(),
            str(profile.get("source_repository") or "").casefold(),
        }
        if candidate in identities:
            return copy.deepcopy(profile)
    return None


def freetoken_model_profiles() -> List[Dict[str, Any]]:
    return [copy.deepcopy(profile) for profile in FREETOKEN_MODEL_PROFILES.values()]


def llama_cpp_model_profile(
    model: str | None = None,
    *,
    model_path: str | None = None,
    served_alias: str | None = None,
) -> Optional[Dict[str, Any]]:
    """Return a copy of the known llama.cpp profile for a selection.

    Lookup accepts the stable AoiTalk model ID, served alias, or a GGUF
    filename.  Unknown IDs intentionally return ``None`` so generic external
    OpenAI-compatible servers retain their existing behaviour.
    """

    # Prefer the explicit selected model ID.  This prevents stale runtime
    # aliases from a previous profile (for example Muse Glimmer -> Qwen hot switch)
    # from changing the new model's defaults.
    candidates = [str(model or "").strip().casefold()]
    if not candidates[0]:
        candidates = []
    candidates.extend(
        [
            str(served_alias or "").strip().casefold(),
            Path(str(model_path or "")).name.strip().casefold(),
        ]
    )
    for candidate in candidates:
        if not candidate:
            continue
        for key, profile in LLAMA_CPP_MODEL_PROFILES.items():
            aliases = {
                str(key).casefold(),
                str(profile.get("id") or "").casefold(),
                str(profile.get("served_alias") or "").casefold(),
                str(profile.get("gguf_filename") or "").casefold(),
                str(profile.get("filename") or "").casefold(),
                str(profile.get("model_filename") or "").casefold(),
                str(profile.get("official_filename") or "").casefold(),
            }
            shard_filenames = profile.get("gguf_filenames")
            if isinstance(shard_filenames, (list, tuple)):
                aliases.update(
                    Path(str(filename)).name.strip().casefold()
                    for filename in shard_filenames
                    if str(filename).strip()
                )
            if candidate in aliases:
                return copy.deepcopy(profile)
    return None


def is_qwen4_gsq_model(model: str | None) -> bool:
    name = Path(str(model or "").strip()).name.casefold()
    return name == LLAMA_CPP_QWEN4_GSQ_ALIAS or any(
        name == shard.casefold() for shard in LLAMA_CPP_QWEN4_GSQ_SHARDS
    )


def llama_cpp_model_profiles() -> List[Dict[str, Any]]:
    """Return registered profiles available for runtime discovery."""

    return [copy.deepcopy(profile) for profile in LLAMA_CPP_MODEL_PROFILES.values()]


def llama_cpp_runtime_distribution(
    model: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> str:
    """Return the trusted runtime-distribution selector for a profile.

    Existing profiles intentionally default to the stock distribution.  The
    returned value is only a logical identifier; repository, release and
    asset trust decisions stay in the runtime manager's allowlist.
    """

    selected = profile
    if selected is None and model:
        selected = llama_cpp_model_profile(model)
    if not isinstance(selected, dict):
        return LLAMA_CPP_RUNTIME_DISTRIBUTION_STOCK
    value = str(
        selected.get("runtime_distribution")
        or LLAMA_CPP_RUNTIME_DISTRIBUTION_STOCK
    ).strip().lower()
    return value or LLAMA_CPP_RUNTIME_DISTRIBUTION_STOCK


def _llama_cpp_safe_metadata_filename(value: Any, *, field: str) -> str:
    """Normalize one trusted profile filename without permitting path input."""

    if not isinstance(value, str):
        raise ValueError(f"{field} must be a filename string")
    filename = value.strip()
    path = Path(filename)
    if (
        not filename
        or filename in {".", ".."}
        or "/" in filename
        or "\\" in filename
        or "\x00" in filename
        or ":" in filename
        or any(char in filename for char in "*?[]")
        or path.is_absolute()
        or path.name != filename
        # ``Path`` on POSIX does not consider ``C:\\foo`` absolute; reject
        # a drive-qualified spelling explicitly for cross-platform safety.
        or bool(re.match(r"^[A-Za-z]:", filename))
    ):
        raise ValueError(f"{field} must be a safe basename")
    return filename


def _llama_cpp_safe_metadata_filenames(
    value: Any,
    *,
    field: str,
) -> list[str]:
    """Normalize an exact filename list and reject duplicates/traversal."""

    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f"{field} must be a non-empty filename list")
    result: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        filename = _llama_cpp_safe_metadata_filename(
            item,
            field=f"{field}[{index}]",
        )
        duplicate_key = filename.casefold()
        if duplicate_key in seen:
            raise ValueError(f"{field} contains duplicate filenames")
        seen.add(duplicate_key)
        result.append(filename)
    return result


_LLAMA_CPP_AUXILIARY_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def llama_cpp_auxiliary_artifacts(
    model: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> list[Dict[str, Any]]:
    """Return a validated generic sidecar-artifact contract.

    This contract is intentionally separate from the MTP metadata: mmproj and
    future launch-time sidecars are ordinary required/optional files, while
    MTP remains a speculative-decoding-specific contract.
    """

    selected = profile
    if selected is None and model:
        selected = llama_cpp_model_profile(model)
    if not isinstance(selected, dict):
        return []
    raw_items = selected.get("auxiliary_artifacts")
    if raw_items is None:
        return []
    if not isinstance(raw_items, (list, tuple)):
        raise ValueError("auxiliary_artifacts must be a list")

    result: list[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_filenames: set[str] = set()
    mmproj_count = 0
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise ValueError(f"auxiliary_artifacts[{index}] must be an object")
        artifact_id = str(raw.get("id") or "").strip().lower()
        kind = str(raw.get("kind") or "").strip().lower()
        if not _LLAMA_CPP_AUXILIARY_ID_PATTERN.fullmatch(artifact_id):
            raise ValueError(f"auxiliary_artifacts[{index}].id is invalid")
        if not _LLAMA_CPP_AUXILIARY_ID_PATTERN.fullmatch(kind):
            raise ValueError(f"auxiliary_artifacts[{index}].kind is invalid")
        if artifact_id in seen_ids:
            raise ValueError("auxiliary_artifacts contains duplicate ids")
        seen_ids.add(artifact_id)
        filename = _llama_cpp_safe_metadata_filename(
            raw.get("filename"),
            field=f"auxiliary_artifacts[{index}].filename",
        )
        if filename.casefold() in seen_filenames:
            raise ValueError("auxiliary_artifacts contains duplicate filenames")
        seen_filenames.add(filename.casefold())
        required = _llama_cpp_metadata_bool(raw.get("required"), default=False)
        normalized: Dict[str, Any] = {
            "id": artifact_id,
            "kind": kind,
            "filename": filename,
            "required": required,
        }
        if raw.get("size_bytes") not in (None, ""):
            size = raw.get("size_bytes")
            if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
                raise ValueError(
                    f"auxiliary_artifacts[{index}].size_bytes is invalid"
                )
            normalized["size_bytes"] = size
        if raw.get("sha256") not in (None, ""):
            digest = str(raw.get("sha256") or "").strip().lower()
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError(
                    f"auxiliary_artifacts[{index}].sha256 is invalid"
                )
            normalized["sha256"] = digest
        if "repository_filename" in raw:
            normalized["repository_filename"] = _llama_cpp_safe_metadata_filename(
                raw["repository_filename"],
                field=f"auxiliary_artifacts[{index}].repository_filename",
            )
        repository_subdir = raw.get("repository_subdir")
        if repository_subdir not in (None, ""):
            if not isinstance(repository_subdir, str):
                raise ValueError(
                    f"auxiliary_artifacts[{index}].repository_subdir is invalid"
                )
            subdir = repository_subdir.strip()
            parts = subdir.split("/")
            if (
                not subdir
                or "\\" in subdir
                or subdir.startswith("/")
                or any(part in {"", ".", ".."} for part in parts)
                or (len(parts[0]) >= 2 and parts[0][1] == ":")
            ):
                raise ValueError(
                    f"auxiliary_artifacts[{index}].repository_subdir is invalid"
                )
            normalized["repository_subdir"] = subdir
        # An artifact may come from a different trusted repository than the
        # profile's main GGUF (for example a control vector).  Both fields
        # are pinned together so a download can never silently follow a
        # moving branch of another repository.
        source_repository = raw.get("source_repository")
        source_revision = raw.get("source_revision")
        if source_repository not in (None, "") or source_revision not in (None, ""):
            repository_text = str(source_repository or "").strip()
            revision_text = str(source_revision or "").strip().lower()
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", repository_text):
                raise ValueError(
                    f"auxiliary_artifacts[{index}].source_repository is invalid"
                )
            if not re.fullmatch(r"[0-9a-f]{40}", revision_text):
                raise ValueError(
                    f"auxiliary_artifacts[{index}].source_revision is invalid"
                )
            normalized["source_repository"] = repository_text
            normalized["source_revision"] = revision_text
        if kind == "mmproj":
            mmproj_count += 1
        result.append(normalized)
    if mmproj_count > 1:
        raise ValueError("auxiliary_artifacts may contain at most one mmproj")
    return copy.deepcopy(result)


def llama_cpp_mmproj_metadata(
    model: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return the one validated mmproj sidecar, if declared."""

    artifacts = llama_cpp_auxiliary_artifacts(model, profile=profile)
    for artifact in artifacts:
        if artifact.get("kind") == "mmproj":
            return artifact
    return None


def llama_cpp_auxiliary_artifact(
    artifact_id: str,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return one validated auxiliary artifact by id, if declared."""

    for artifact in llama_cpp_auxiliary_artifacts(profile=profile):
        if artifact.get("id") == artifact_id:
            return artifact
    return None


def _llama_cpp_required_auxiliary(
    profile: Optional[Dict[str, Any]], artifact_id: Any, *, field: str
) -> Dict[str, Any]:
    artifact = llama_cpp_auxiliary_artifact(str(artifact_id or ""), profile=profile)
    if artifact is None or not artifact.get("required"):
        raise ValueError(f"{field} must name a required auxiliary artifact")
    return artifact


def llama_cpp_speculative_metadata(
    model: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return the validated non-MTP speculative-decoding contract, if any.

    This is separate from ``mtp``: a DFlash draft is a required companion
    artifact launched with ``--model-draft`` / ``--spec-type draft-dflash``,
    not an optional MTP toggle.
    """

    selected = profile
    if selected is None and model:
        selected = llama_cpp_model_profile(model)
    if not isinstance(selected, dict):
        return None
    raw = selected.get("speculative")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("speculative must be an object")
    spec_type = str(raw.get("type") or "").strip().lower()
    if spec_type != "draft-dflash":
        raise ValueError("speculative.type is unsupported")
    draft = _llama_cpp_required_auxiliary(
        selected, raw.get("draft_artifact_id"), field="speculative.draft_artifact_id"
    )
    n_max = raw.get("n_max")
    if isinstance(n_max, bool) or not isinstance(n_max, int) or not 1 <= n_max <= 64:
        raise ValueError("speculative.n_max is invalid")
    return {"type": spec_type, "draft_artifact": draft, "n_max": n_max}


def llama_cpp_control_vector_metadata(
    model: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return the validated runtime control-vector contract, if any."""

    selected = profile
    if selected is None and model:
        selected = llama_cpp_model_profile(model)
    if not isinstance(selected, dict):
        return None
    raw = selected.get("control_vector")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("control_vector must be an object")
    artifact = _llama_cpp_required_auxiliary(
        selected, raw.get("artifact_id"), field="control_vector.artifact_id"
    )
    scale = raw.get("scale")
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not 0 < float(scale) <= 4:
        raise ValueError("control_vector.scale is invalid")
    mode = str(raw.get("mode") or "").strip().lower()
    if mode != "project":
        raise ValueError("control_vector.mode is unsupported")
    layer_range = raw.get("layer_range")
    if (
        not isinstance(layer_range, (list, tuple))
        or len(layer_range) != 2
        or any(isinstance(v, bool) or not isinstance(v, int) for v in layer_range)
        or not 0 <= layer_range[0] <= layer_range[1] <= 512
    ):
        raise ValueError("control_vector.layer_range is invalid")
    return {
        "artifact": artifact,
        "scale": float(scale),
        "mode": mode,
        "layer_range": [int(layer_range[0]), int(layer_range[1])],
    }


def llama_cpp_required_capabilities(
    model: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> list[str]:
    """Return CLI tokens the llama-server build must advertise in --help."""

    selected = profile
    if selected is None and model:
        selected = llama_cpp_model_profile(model)
    if not isinstance(selected, dict):
        return []
    raw = selected.get("required_llama_cpp_capabilities")
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise ValueError("required_llama_cpp_capabilities must be a list")
    result: list[str] = []
    for item in raw:
        token = str(item or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*|--[a-z0-9][a-z0-9-]*", token):
            raise ValueError("required_llama_cpp_capabilities entry is invalid")
        if token not in result:
            result.append(token)
    return result


def _llama_cpp_mtp_embedded_variant(raw: Any) -> Optional[Dict[str, Any]]:
    """Return a safe copy of the optional embedded variant declaration."""

    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("mtp.embedded_variant must be an object")
    primary = _llama_cpp_safe_metadata_filename(
        raw.get("primary_filename"),
        field="mtp.embedded_variant.primary_filename",
    )
    filenames = _llama_cpp_safe_metadata_filenames(
        raw.get("filenames"),
        field="mtp.embedded_variant.filenames",
    )
    if filenames[0] != primary:
        raise ValueError(
            "mtp.embedded_variant.primary_filename must be the first filename"
        )
    return {
        "primary_filename": primary,
        "filenames": filenames,
    }


def _llama_cpp_metadata_bool(value: Any, *, default: bool = False) -> bool:
    """Parse metadata booleans without treating ``"false"`` as truthy."""

    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value) if value in (0, 1) else default
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
    return default


def llama_cpp_mtp_metadata(
    model: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return the selected managed profile's MTP contract.

    The nested profile metadata is the single source of truth for whether
    MTP is supported, whether the UI should default the toggle on, and which
    (if any) companion draft filenames may be discovered.  Unknown profiles,
    including the external ``local-model`` endpoint, return ``None``.
    """

    selected = profile
    if selected is None and model:
        selected = llama_cpp_model_profile(model)
    if not isinstance(selected, dict):
        return None
    raw = selected.get("mtp")
    if not isinstance(raw, dict):
        return {
            "supported": False,
            "default_enabled": False,
            "mode": LLAMA_CPP_MTP_MODE_UNAVAILABLE,
            "companion_filenames": [],
            "reason": "選択したllama.cpp profileはMTP metadataを宣言していません。",
        }
    filenames = raw.get("companion_filenames")
    if filenames in (None, "", []):
        # Accept the singular alias used by catalog/UI payloads while
        # normalizing all runtime discovery through one canonical list.
        filenames = raw.get("artifact_filename") or raw.get("companion_filename")
    if isinstance(filenames, str):
        filenames = [filenames]
    elif not isinstance(filenames, (list, tuple)):
        filenames = []
    if filenames:
        normalized_filenames = _llama_cpp_safe_metadata_filenames(
            filenames,
            field="mtp.companion_filenames",
        )
    else:
        normalized_filenames = []
    mode = str(raw.get("mode") or "").strip().lower()
    if mode not in {
        LLAMA_CPP_MTP_MODE_EMBEDDED,
        LLAMA_CPP_MTP_MODE_COMPANION,
        LLAMA_CPP_MTP_MODE_UNAVAILABLE,
    }:
        mode = LLAMA_CPP_MTP_MODE_UNAVAILABLE
    reason = str(raw.get("reason") or "").strip()
    if not reason:
        reason = (
            "選択したllama.cpp profileに互換性のあるMTP artifactが宣言されていません。"
        )
    result = {
        "supported": _llama_cpp_metadata_bool(raw.get("supported")),
        "default_enabled": _llama_cpp_metadata_bool(raw.get("default_enabled")),
        "mode": mode,
        "companion_filenames": normalized_filenames,
        "artifact_required": _llama_cpp_metadata_bool(
            raw.get("artifact_required")
            if raw.get("artifact_required") is not None
            else raw.get("required")
        ),
        "reason": reason,
    }
    minimum_value = raw.get("minimum_llama_cpp_build")
    if minimum_value not in (None, ""):
        if isinstance(minimum_value, bool):
            raise ValueError(
                "mtp.minimum_llama_cpp_build must be a positive integer"
            )
        if isinstance(minimum_value, float) and not minimum_value.is_integer():
            raise ValueError(
                "mtp.minimum_llama_cpp_build must be a positive integer"
            )
        try:
            minimum = int(minimum_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "mtp.minimum_llama_cpp_build must be a positive integer"
            ) from exc
        if minimum <= 0:
            raise ValueError(
                "mtp.minimum_llama_cpp_build must be a positive integer"
            )
        result["minimum_llama_cpp_build"] = minimum

    required_commit = str(raw.get("required_llama_cpp_commit") or "").strip().lower()
    if required_commit:
        if not re.fullmatch(r"[0-9a-f]{7,40}", required_commit):
            raise ValueError("mtp.required_llama_cpp_commit must be a git SHA")
        result["required_llama_cpp_commit"] = required_commit

    embedded_variant = _llama_cpp_mtp_embedded_variant(raw.get("embedded_variant"))
    embedded_in_primary = _llama_cpp_metadata_bool(raw.get("embedded_in_primary"))
    if embedded_variant is not None:
        if mode != LLAMA_CPP_MTP_MODE_EMBEDDED:
            raise ValueError("mtp.embedded_variant requires mode=embedded")
        result["embedded_variant"] = embedded_variant
    if embedded_in_primary:
        if mode != LLAMA_CPP_MTP_MODE_EMBEDDED:
            raise ValueError("mtp.embedded_in_primary requires mode=embedded")
        if embedded_variant is not None:
            raise ValueError(
                "mtp.embedded_in_primary cannot be combined with embedded_variant"
            )
        result["embedded_in_primary"] = True
    if "required" in raw:
        result["required"] = _llama_cpp_metadata_bool(raw.get("required"))
    return copy.deepcopy(result)


def llama_cpp_profile_capabilities(
    model: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return a managed profile's declared capabilities as a deep copy.

    ``None`` is intentional for unknown/external profiles so callers can
    preserve the generic ``local-model`` behaviour instead of treating an
    absent declaration as an affirmative capability claim.
    """

    selected = profile
    if selected is None and model:
        selected = llama_cpp_model_profile(model)
    if not isinstance(selected, dict):
        return None
    capabilities = selected.get("capabilities")
    if not isinstance(capabilities, dict):
        return None
    return copy.deepcopy(capabilities)


def llama_cpp_thinking_mode(
    model: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Return an explicitly declared thinking-mode contract for a profile.

    ``None`` preserves generic local-server behavior.  ``always`` is used by
    models whose official chat template always emits a reasoning section and
    therefore must never inherit a non-thinking fallback.
    """

    selected = profile
    if selected is None and model:
        selected = llama_cpp_model_profile(model)
    if not isinstance(selected, dict):
        return None
    value = str(selected.get("thinking_mode") or "").strip().lower()
    return value or None


def llama_cpp_reasoning_effort_metadata(
    model: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return the canonical reasoning-effort contract for a managed profile.

    Unknown profiles (including the operator-owned ``local-model`` endpoint)
    return ``None`` so callers can retain their existing generic local mode
    semantics.  A deep copy keeps API/session projections from mutating the
    registry.
    """

    selected = profile
    if selected is None and model:
        selected = llama_cpp_model_profile(model)
    if not isinstance(selected, dict):
        return None
    options = selected.get("reasoning_effort_options")
    default = str(selected.get("reasoning_effort_default") or "").strip()
    wire = selected.get("reasoning_effort_wire")
    if not isinstance(options, (list, tuple)) or not options or not default:
        return None
    normalized_options = [str(value).strip() for value in options if str(value).strip()]
    if default not in normalized_options:
        return None
    return {
        "options": normalized_options,
        "default": default,
        "supports_disable": bool(selected.get("reasoning_effort_supports_disable")),
        # Keep malformed/missing wire metadata visible to runtime callers.
        # They must fail closed instead of silently falling back to a
        # hard-coded transport/path.
        "wire": copy.deepcopy(wire) if isinstance(wire, dict) else None,
    }


def llama_cpp_reasoning_effort_request_extra_body(
    model: str | None = None,
    effort: str | None = None,
    *,
    profile: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Project a managed profile's effort onto its declared wire contract.

    The profile metadata is the sole source for transport and nested path.
    Unknown profiles and malformed wire metadata return ``None`` so callers
    can retain generic local behaviour or fail closed, respectively; no
    default wire shape is inferred here.
    """

    metadata = llama_cpp_reasoning_effort_metadata(model, profile=profile)
    if not metadata:
        return None
    selected_effort = str(
        metadata["default"] if effort is None else effort
    ).strip().lower()
    options = metadata.get("options") or []
    if selected_effort not in options:
        raise ValueError(
            "Unsupported reasoning effort for managed local profile: "
            f"{effort!r}; expected one of {options}"
        )

    wire = metadata.get("wire")
    if not isinstance(wire, dict):
        return None
    transport_value = wire.get("transport")
    path_value = wire.get("path")
    if not isinstance(transport_value, str) or not isinstance(path_value, str):
        return None
    transport = transport_value.strip().lower()
    path = path_value.strip()
    path_parts = path.split(".") if path else []
    if transport != "extra_body" or not path_parts or any(
        not part.strip() or part.strip() in {".", ".."} for part in path_parts
    ):
        return None

    if wire.get("paired_enable_thinking") is True:
        if path_parts != ["chat_template_kwargs", "reasoning_effort"]:
            return None
        return {"chat_template_kwargs": {
            "reasoning_effort": selected_effort,
            "enable_thinking": selected_effort != "off",
        }}

    value: Any = selected_effort
    for part in reversed(path_parts):
        value = {part.strip(): value}
    return value if isinstance(value, dict) else None


def llama_cpp_reasoning_effort_options(model: str | None = None) -> List[str]:
    metadata = llama_cpp_reasoning_effort_metadata(model)
    return list(metadata["options"]) if metadata else []


def llama_cpp_reasoning_effort_default(model: str | None = None) -> Optional[str]:
    metadata = llama_cpp_reasoning_effort_metadata(model)
    return str(metadata["default"]) if metadata else None


def llama_cpp_profile_legacy_kind(profile: Optional[Dict[str, Any]]) -> str:
    """Return a legacy compatibility kind without leaking model IDs.

    This is intentionally kept in the profile registry module; orchestration
    and catalog layers should consume profile metadata/helpers rather than
    comparing a Muse Glimmer/Qwen model ID directly.
    """

    if not profile:
        return ""
    if str(profile.get("id") or "").casefold() == LLAMA_CPP_MUSE_GLIMMER_MODEL_ALIAS:
        return "muse-glimmer"
    return ""


def llama_cpp_runtime_declared(settings: Any) -> bool:
    """Return whether nested settings meaningfully opt into llama.cpp.

    A config overlay may retain keys with ``None`` values after a profile
    switch.  Treat that shape as unset rather than inferring ownership from
    dictionary truthiness; only runtime markers (path, alias, executable,
    profile/runtime metadata, or an explicit managed flag) opt into the
    generic llama.cpp endpoint.
    """

    def _meaningful(value: Any) -> bool:
        if value is None:
            return False
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return bool(value.strip())
        if isinstance(value, dict):
            return any(_meaningful(item) for item in value.values())
        if isinstance(value, (list, tuple, set)):
            return any(_meaningful(item) for item in value)
        return True

    if not isinstance(settings, dict):
        return False
    for key in _LLAMA_CPP_RUNTIME_MARKER_KEYS:
        value = settings.get(key)
        if key in {"runtime", "server_profile"}:
            marker = str(value or "").strip().casefold().replace(".", "_")
            if marker in {"", "external", "external_http", "custom", "none", "null"}:
                continue
        if _meaningful(value):
            return True
    return False

EXO_MODEL_IDS = (
    "mlx-community/Llama-3.2-1B-Instruct-4bit",
    "mlx-community/Llama-3.2-3B-Instruct-4bit",
)

MLX_LM_MODEL_IDS = (
    "mlx-community/Mistral-7B-Instruct-v0.3-4bit",
)

_EXO_MODEL_SET = {model.casefold() for model in EXO_MODEL_IDS}
_MLX_LM_MODEL_SET = {model.casefold() for model in MLX_LM_MODEL_IDS}
SUPPORTED_SERVER_PROFILES = (
    "strata",
    "auto",
    "sglang",
    "vllm",
    "llama.cpp",
    "freetoken",
    "ollama",
    "lm-studio",
    "custom",
)


def is_macos(platform_name: Optional[str] = None) -> bool:
    value = (platform_name or sys.platform or "").casefold()
    return value.startswith("darwin") or value == "macos"


def normalize_openai_compatible_base_url(base_url: str) -> str:
    clean = (base_url or DEFAULT_OPENAI_COMPATIBLE_LOCAL_BASE_URL).strip().rstrip("/")
    if clean.endswith("/v1"):
        return clean
    return f"{clean}/v1"


def _config_get(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    getter = getattr(config, "get", None)
    if callable(getter):
        missing = object()
        try:
            value = getter(key, missing)
        except TypeError:
            value = missing
        if value is not missing:
            return value
    if isinstance(config, dict):
        value: Any = config
        for part in key.split("."):
            if not isinstance(value, dict) or part not in value:
                return default
            value = value[part]
        return value
    return default


def managed_local_runtime_for_model(
    config: Any = None,
    model: str | None = None,
) -> Optional[str]:
    """Return the selected local runtime identity, independently of ownership.

    The selected model identity is authoritative. Stale nested runtime state
    from a previous selection is never allowed to override a trusted profile.
    ``local-model`` remains the explicit operator-owned external sentinel.
    """

    selected_model = str(
        model
        or _config_get(config, "openai_compatible_local.model", "")
        or _config_get(config, "llm_model", "")
        or ""
    ).strip()
    if not selected_model or selected_model.casefold() == "local-model":
        return None

    if is_basalt_model(selected_model):
        return "basalt"
    if strata_model_profile(selected_model) is not None:
        return "strata"
    if freetoken_model_profile(selected_model) is not None:
        return "freetoken"
    if llama_cpp_model_profile(selected_model) is not None:
        return "llama_cpp"

    # Preserve the existing generic llama.cpp/custom-GGUF compatibility, but
    # only when the persisted served alias explicitly identifies this model.
    # A stale model_path alone is insufficient to claim a new selection.
    raw_llama = _config_get(config, "openai_compatible_local.llama_cpp", {})
    if isinstance(raw_llama, dict) and llama_cpp_runtime_declared(raw_llama):
        alias = str(
            os.getenv("LLAMA_CPP_MODEL_ALIAS")
            or raw_llama.get("model_alias")
            or ""
        ).strip()
        if alias and alias.casefold() == selected_model.casefold():
            return "llama_cpp"

    return None


def _configured_base_url(config: Any) -> str:
    return str(
        os.getenv("OPENAI_COMPATIBLE_LOCAL_BASE_URL")
        or _config_get(config, "openai_compatible_local.base_url")
        or _config_get(config, "openai_compatible_local_base_url")
        or ""
    ).strip()


def _is_default_base_url(base_url: str) -> bool:
    if not base_url:
        return True
    return (
        normalize_openai_compatible_base_url(base_url)
        == DEFAULT_OPENAI_COMPATIBLE_LOCAL_BASE_URL
    )


def _freetoken_runtime_base_url(
    config: Any,
    *,
    model: str = "",
) -> Optional[str]:
    """Resolve the managed FreeToken loopback endpoint for a trusted profile."""

    if managed_local_runtime_for_model(config, model) != "freetoken":
        return None

    raw = _config_get(config, "openai_compatible_local.freetoken", {})
    raw = raw if isinstance(raw, dict) else {}
    configured = _configured_base_url(config)
    auto_start = raw.get("auto_start", True)
    manual_endpoint = (
        isinstance(auto_start, str)
        and auto_start.strip().lower() in {"0", "false", "no", "off"}
    ) or auto_start is False

    # A known profile can still be connected to an operator-owned endpoint.
    # In that case preserve the explicitly configured non-default URL.
    if manual_endpoint and configured and not _is_default_base_url(configured):
        return None

    host = str(raw.get("host") or FREETOKEN_DEFAULT_HOST).strip()
    if not host:
        host = FREETOKEN_DEFAULT_HOST
    try:
        port = int(raw.get("port", FREETOKEN_DEFAULT_PORT))
    except (TypeError, ValueError):
        port = FREETOKEN_DEFAULT_PORT
    if not (1 <= port <= 65535):
        port = FREETOKEN_DEFAULT_PORT
    if host in {"0.0.0.0", "::", "[::]", "::0"}:
        host = "127.0.0.1"
    host_for_url = (
        host if ":" not in host or host.startswith("[") else f"[{host}]"
    )
    return normalize_openai_compatible_base_url(
        f"http://{host_for_url}:{port}"
    )


def _llama_cpp_runtime_base_url(
    config: Any,
    *,
    model: str = "",
) -> Optional[str]:
    """Resolve the llama.cpp host/port pair when that runtime owns selection."""

    raw = _config_get(config, "openai_compatible_local.llama_cpp", {})
    # A lightweight config object (for example during first-run or tests) may
    # not materialize the defaults tree yet.  Muse Glimmer selection and the explicit
    # LLAMA_CPP_* environment overrides still identify this runtime without a
    # persisted nested dictionary.
    if not isinstance(raw, dict):
        raw = {}
    selected_model = str(
        model
        or _config_get(config, "openai_compatible_local.model", "")
        or _config_get(config, "llm_model", "")
        or ""
    ).strip()
    # ``local-model`` is the user-managed external OpenAI-compatible
    # endpoint.  Even a stale nested alias/path must never redirect it to the
    # llama.cpp host/port defaults.
    if selected_model.casefold() == "local-model":
        return None
    configured = _configured_base_url(config)
    auto_start_value = os.getenv("LLAMA_CPP_AUTO_START")
    if auto_start_value is None:
        auto_start_value = raw.get("auto_start", True)
    manual_endpoint = (
        isinstance(auto_start_value, str)
        and auto_start_value.strip().lower() in {"0", "false", "no", "off"}
    ) or auto_start_value is False
    # ``auto_start=false`` is the explicit contract for an operator-owned
    # OpenAI-compatible endpoint.  Known profile metadata still applies to
    # request formatting, but it must not redirect a configured non-default
    # endpoint to llama.cpp's managed host/port.
    if manual_endpoint and configured and not _is_default_base_url(configured):
        return None
    alias = str(os.getenv("LLAMA_CPP_MODEL_ALIAS") or "").strip()
    if not alias:
        raw_alias = raw.get("model_alias")
        if raw_alias is not None and str(raw_alias).strip():
            alias = str(raw_alias).strip()
    profile = llama_cpp_model_profile(selected_model)
    # Stale GGUF paths do not claim a different manual server's model.
    if profile is None and not (
        (alias and selected_model.casefold() == alias.casefold())
        or (not configured and not alias and llama_cpp_runtime_declared(raw))
    ):
        return None
    host = str(
        os.getenv("LLAMA_CPP_HOST")
        or raw.get("host")
        or LLAMA_CPP_DEFAULT_HOST
    ).strip() or LLAMA_CPP_DEFAULT_HOST
    port_value = os.getenv("LLAMA_CPP_PORT") or raw.get("port", LLAMA_CPP_DEFAULT_PORT)
    try:
        port = int(port_value)
    except (TypeError, ValueError):
        port = LLAMA_CPP_DEFAULT_PORT
    if not (1 <= port <= 65535):
        port = LLAMA_CPP_DEFAULT_PORT
    if host in {"0.0.0.0", "::", "[::]", "::0"}:
        host = "127.0.0.1"
    host_for_url = host if ":" not in host or host.startswith("[") else f"[{host}]"
    return normalize_openai_compatible_base_url(f"http://{host_for_url}:{port}/v1")


def local_server_profile_for_model(
    model: str,
    *,
    platform_name: Optional[str] = None,
) -> Optional[Dict[str, str]]:
    if is_basalt_model(model):
        return {"server": "basalt", "server_label": "Basalt", "base_url": basalt_base_url(model)}
    if not is_macos(platform_name):
        return None

    model_id = str(model or "").strip()
    normalized = model_id.casefold()
    if normalized in _EXO_MODEL_SET:
        return {
            "server": "exo",
            "server_label": "exo",
            "base_url": EXO_BASE_URL,
        }
    if normalized in _MLX_LM_MODEL_SET:
        return {
            "server": "mlx-lm",
            "server_label": "MLX LM",
            "base_url": MLX_LM_BASE_URL,
        }
    return None


def openai_compatible_local_base_url(
    config: Any = None,
    *,
    model: Optional[str] = None,
    platform_name: Optional[str] = None,
) -> str:
    # An Enterprise external deployment owns this endpoint outside AoiTalk.
    # Check it before the model-profile runtime resolver, otherwise a stale
    # llama.cpp profile can redirect host.docker.internal to 127.0.0.1:8080.
    try:
        from src.llm.deployment_resolver import resolve_llm_deployment

        deployment = resolve_llm_deployment(config)
        if (
            deployment is not None
            and deployment.backend == "external"
            and deployment.effective_provider == "openai_compatible_local"
            and deployment.effective_base_url
        ):
            return normalize_openai_compatible_base_url(
                deployment.effective_base_url
            )
    except Exception:
        # Preserve the historical local resolver when deployment metadata is
        # unavailable during lightweight import/test paths.
        pass

    configured = _configured_base_url(config)
    selected_model = str(
        model
        or _config_get(config, "openai_compatible_local.model")
        or _config_get(config, "llm_model")
        or ""
    ).strip()

    if is_basalt_model(selected_model):
        return basalt_base_url(selected_model)
    if strata_model_profile(selected_model) is not None:
        # Strata's runtime settings own Personal loopback; manual/LAN endpoints
        # remain operator-owned. Never fall through to stale llama.cpp fields.
        from src.services.strata_runtime import strata_base_url

        return strata_base_url(config, model=selected_model)

    freetoken_runtime_url = _freetoken_runtime_base_url(
        config,
        model=selected_model,
    )
    if freetoken_runtime_url:
        return freetoken_runtime_url

    profile = local_server_profile_for_model(
        selected_model,
        platform_name=platform_name,
    )
    if profile:
        return normalize_openai_compatible_base_url(profile["base_url"])

    llama_runtime_url = _llama_cpp_runtime_base_url(
        config,
        model=selected_model,
    )
    if llama_runtime_url:
        return llama_runtime_url

    if configured and not _is_default_base_url(configured):
        return normalize_openai_compatible_base_url(configured)

    if configured:
        return normalize_openai_compatible_base_url(configured)
    return DEFAULT_OPENAI_COMPATIBLE_LOCAL_BASE_URL


def managed_windows_base_urls(config: Any) -> list[str]:
    from urllib.parse import urlsplit

    from src.services.strata_runtime import strata_base_url
    from .basalt_profile import basalt_model_options

    urls = [
        _llama_cpp_runtime_base_url(config, model=llama_cpp_model_profiles()[0]["id"]),
        _freetoken_runtime_base_url(config, model=FREETOKEN_QWEN3_06B_MODEL_ID),
        *(option["base_url"] for option in basalt_model_options("win32")),
    ]
    configured = _configured_base_url(config)
    # Probe registered ports even when their former bundled weights are retired.
    for model in STRATA_MODEL_PROFILES:
        try:
            url = strata_base_url(config, model=model)
        except (ValueError, TypeError):
            continue
        if _is_default_base_url(configured) or url != normalize_openai_compatible_base_url(configured):
            urls.append(url)
    return list(dict.fromkeys(
        url for url in urls if url and urlsplit(url).hostname in {"127.0.0.1", "localhost", "::1"}
    ))


def local_api_key_for_url(config: Any, base_url: str) -> str:
    """Bind credentials to their configured endpoint, including its path."""
    from .deployment_resolver import resolve_llm_deployment

    deployment = resolve_llm_deployment(config)
    configured = _configured_base_url(config)
    if deployment and deployment.backend == "external":
        configured = deployment.effective_base_url
    endpoint = normalize_openai_compatible_base_url(base_url)
    target = _config_get(config, "runtime.target_base_url")
    key = _config_get(config, "runtime.target_api_key")
    if key and target and endpoint == normalize_openai_compatible_base_url(target):
        return str(key)
    if endpoint != normalize_openai_compatible_base_url(configured):
        return ""
    return str(
        (key if not target else None)
        or os.getenv("OPENAI_COMPATIBLE_LOCAL_API_KEY")
        or _config_get(config, "openai_compatible_local.api_key")
        or _config_get(config, "openai_compatible_local_api_key")
        or ""
    )


def openai_compatible_local_discovery_base_urls(
    config: Any = None,
    *,
    model: Optional[str] = None,
    platform_name: Optional[str] = None,
) -> List[str]:
    operator_owned_external = False
    try:
        from src.llm.deployment_resolver import resolve_llm_deployment

        deployment = resolve_llm_deployment(config)
        operator_owned_external = bool(
            deployment is not None
            and deployment.backend == "external"
            and deployment.effective_provider == "openai_compatible_local"
        )
    except Exception:
        pass
    urls = [
        openai_compatible_local_base_url(
            config,
            model=model,
            platform_name=platform_name,
        )
    ]
    if not operator_owned_external:
        urls.append(_configured_base_url(config) or DEFAULT_OPENAI_COMPATIBLE_LOCAL_BASE_URL)
        if is_macos(platform_name):
            urls.extend([EXO_BASE_URL, MLX_LM_BASE_URL])
        elif (platform_name or sys.platform).lower().startswith("win"):
            urls.extend(managed_windows_base_urls(config))

    result: List[str] = []
    seen = set()
    for url in urls:
        normalized = normalize_openai_compatible_base_url(url)
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def macos_openai_compatible_local_model_options(
    *,
    platform_name: Optional[str] = None,
) -> List[Dict[str, Any]]:
    if not is_macos(platform_name):
        return []

    return [
        {
            "id": EXO_MODEL_IDS[0],
            "label": "exo / Llama 3.2 1B Instruct 4bit",
            "description": "Routes to the exo OpenAI-compatible API on macOS.",
            "base_url": EXO_BASE_URL,
            "server": "exo",
            "server_label": "exo",
            "source": "platform-suggested",
            "source_label": "macOS/exo",
        },
        {
            "id": EXO_MODEL_IDS[1],
            "label": "exo / Llama 3.2 3B Instruct 4bit",
            "description": "Routes to the exo OpenAI-compatible API on macOS.",
            "base_url": EXO_BASE_URL,
            "server": "exo",
            "server_label": "exo",
            "source": "platform-suggested",
            "source_label": "macOS/exo",
        },
        {
            "id": MLX_LM_MODEL_IDS[0],
            "label": "MLX LM / Mistral 7B Instruct v0.3 4bit",
            "description": "Routes to the MLX LM OpenAI-compatible API on macOS.",
            "base_url": MLX_LM_BASE_URL,
            "server": "mlx-lm",
            "server_label": "MLX LM",
            "source": "platform-suggested",
            "source_label": "macOS/MLX",
        },
    ]


def openai_compatible_server_profile(
    config: Any = None,
    *,
    base_url: str = "",
    provider: str = "openai_compatible_local",
) -> Dict[str, Any]:
    """Resolve a conservative server profile.

    ``auto`` only detects a provider; it never sends server-specific cache
    parameters.  Such parameters are sent only for an explicit profile.
    """
    configured = str(
        _config_get(config, "openai_compatible_local.server_profile", "auto") or "auto"
    ).strip().lower()
    aliases = {"llamacpp": "llama.cpp", "llama-cpp": "llama.cpp", "lmstudio": "lm-studio"}
    configured = aliases.get(configured, configured)
    if configured not in SUPPORTED_SERVER_PROFILES:
        configured = "auto"

    url = (base_url or "").casefold()
    selected_model = str(
        _config_get(config, "openai_compatible_local.model", "")
        or _config_get(config, "llm_model", "")
        or ""
    ).strip()
    managed_runtime = managed_local_runtime_for_model(
        config,
        selected_model,
    )
    if configured == "auto":
        if managed_runtime == "strata":
            name = "strata"
        elif managed_runtime == "freetoken":
            name = "freetoken"
        elif managed_runtime == "llama_cpp":
            name = "llama.cpp"
        elif provider == "sglang" or ":30000" in url or "sglang" in url:
            name = "sglang"
        elif provider == "ollama" or ":11434" in url or "ollama" in url:
            name = "ollama"
        elif "vllm" in url:
            name = "vllm"
        elif "llama" in url or "llama.cpp" in url:
            name = "llama.cpp"
        elif "lmstudio" in url or "lm-studio" in url:
            name = "lm-studio"
        else:
            name = "auto"
    else:
        name = configured

    cache_mode = {
        "sglang": "radix",
        "vllm": "automatic_prefix_caching",
        "llama.cpp": "slot_kv_cache",
        "freetoken": "server-managed",
        "strata": "server-managed",
        "ollama": "cache_prompt",
        "lm-studio": "server-managed",
        "custom": "custom",
        "auto": "unknown",
    }[name]
    cache_config = _config_get(config, "openai_compatible_local.cache", {}) or {}
    configured_cache_mode = (
        str(cache_config.get("mode", "auto") or "auto").strip().lower()
        if isinstance(cache_config, dict)
        else "auto"
    )
    if configured_cache_mode not in {"", "auto"}:
        cache_mode = configured_cache_mode
    cache_supported = name != "auto" and configured_cache_mode not in {
        "disabled",
        "off",
        "none",
    }
    extra_body = cache_config.get("extra_body", {}) if isinstance(cache_config, dict) else {}
    return {
        "name": name,
        "cache_mode": cache_mode,
        "cache_supported": cache_supported,
        "request_extra_body": dict(extra_body) if isinstance(extra_body, dict) else {},
        "metrics_source": {
            "sglang": "server_metrics_if_available",
            "vllm": "server_metrics_if_available",
            "llama.cpp": "response_timings",
            "freetoken": "response_usage",
            "ollama": "ollama_native_or_openai_compatible_response",
        }.get(name, "response_usage"),
        "supports_keep_alive": name == "ollama",
        "supports_session_affinity": name in {"sglang", "vllm", "llama.cpp"},
        "capability_detection": configured == "auto",
    }
