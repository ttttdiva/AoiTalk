"""Pinned, process-local Windows inference kernels for Torchcast's no-cache forward."""
from __future__ import annotations

import importlib.metadata
import inspect
import math
import os
from pathlib import Path
import sys

RELATIVE_ROOT = Path("cache/local-llm-runtime/torchcast-kernels/py312-torch210-cu128")
VERSIONS = {
    "triton-windows": "3.6.0.post26",
    "fla-core": "0.4.2",
    "flash-linear-attention": "0.4.2",
}


def overlay_available(root: Path) -> bool:
    if sys.platform != "win32" or sys.version_info[:2] != (3, 12):
        return False
    site = root / "site"
    if not site.is_dir():
        return False
    installed = {d.metadata["Name"].lower().replace("_", "-"): d.version
                 for d in importlib.metadata.distributions(path=[str(site)])}
    return all(installed.get(name) == version for name, version in VERSIONS.items())


def activate_overlay(root: Path) -> bool:
    """The shared interpreter and its site-packages remain unchanged."""
    if not overlay_available(root):
        return False
    for key, expected in (("torch", "2.10.0+cu128"), ("transformers", "5.17.0")):
        if importlib.metadata.version(key) != expected:
            print(f"Torchcast fast kernels disabled: incompatible {key}", flush=True)
            return False
    site = (root / "site").resolve()
    # Triton discovers its bundled compiler using sysconfig's *shared* venv
    # platlib, not the overlay on sys.path. Select the pinned wheel's tools
    # explicitly; otherwise it can pick clang without the MSVC/UCRT headers,
    # or inherit the unrelated system CUDA 13.x toolkit.
    tcc = site / "triton/runtime/tcc/tcc.exe"
    cuda = site / "triton/backends/nvidia"
    if not tcc.is_file() or not (cuda / "bin/ptxas.exe").is_file():
        print("Torchcast fast kernels disabled: bundled compiler missing", flush=True)
        return False
    cache = root / "triton-cache-cu128-tcc"
    cache.mkdir(parents=True, exist_ok=True)
    os.environ.update(CC=str(tcc), CUDA_PATH=str(cuda), TRITON_CACHE_DIR=str(cache.resolve()))
    sys.path.insert(0, str(site))
    return True


def bind_forward_kernels(modeling, conv, gated_delta):
    """Replace only full-sequence forward calls in the dedicated serving process.

    Transformers 5.17 removed its old is_fast_path_available marker. Torchcast
    1.3.1 still checks it, so expose it only while both forward kernels are bound.
    The official FLA short convolution is [B,T,D], whereas HF is [B,D,T].
    Torchcast never uses the cached single-token decode branch.
    """
    original = (inspect.unwrap(modeling.causal_conv1d_fn),
                inspect.unwrap(modeling.torch_chunk_gated_delta_rule))

    def convolution(hidden_states, weight, bias=None, activation=None, **kwargs):
        # Same dtype and causal padding semantics as the HF reference.
        if activation not in (None, "silu", "swish") or kwargs.get("seq_idx") is not None:
            return original[0](hidden_states, weight, bias, activation, **kwargs)
        y, _ = conv(x=hidden_states.transpose(1, 2).to(weight.dtype).contiguous(),
                    weight=weight.contiguous(), bias=bias,
                    activation=activation, backend="triton",
                    output_final_state=False)
        return y.transpose(1, 2).to(hidden_states.dtype)

    def delta(query, key, value, g, beta, chunk_size=64, initial_state=None,
              output_final_state=False, use_qk_l2norm_in_kernel=False, **kwargs):
        if chunk_size != 64:
            return original[1](query, key, value, g, beta, chunk_size=chunk_size,
                               initial_state=initial_state, output_final_state=output_final_state,
                               use_qk_l2norm_in_kernel=use_qk_l2norm_in_kernel, **kwargs)
        return gated_delta(query, key, value, g=g, beta=beta, initial_state=initial_state,
                           output_final_state=output_final_state,
                           use_qk_l2norm_in_kernel=use_qk_l2norm_in_kernel,
                           cu_seqlens=kwargs.get("cu_seqlens"))

    def use_fast():
        modeling.causal_conv1d_fn = convolution
        modeling.torch_chunk_gated_delta_rule = delta
        modeling.is_fast_path_available = True

    def use_reference():
        modeling.causal_conv1d_fn, modeling.torch_chunk_gated_delta_rule = original
        modeling.is_fast_path_available = False

    return use_fast, use_reference


def decision_difference(fast, reference) -> float:
    """Check both probability calibration and selected closed-set choice."""
    if fast.keys() != reference.keys():
        raise ValueError("decision keys differ")
    differences = []
    for key, a in fast.items():
        b = reference[key]
        if a["type"] != b["type"] or a.get("choice") != b.get("choice"):
            raise ValueError("decision changed")
        if a["type"] == "noul":
            if (a["noul"] >= .5) != (b["noul"] >= .5):
                raise ValueError("noul decision changed")
            differences.append(abs(a["noul"] - b["noul"]))
        else:
            if a["probabilities"].keys() != b["probabilities"].keys():
                raise ValueError("probability keys differ")
            differences.extend(abs(p - b["probabilities"][k]) for k, p in a["probabilities"].items())
    if not differences or not all(math.isfinite(d) for d in differences):
        raise ValueError("non-finite decision")
    return max(differences)
