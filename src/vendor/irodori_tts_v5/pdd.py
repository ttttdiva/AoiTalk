"""AoiTalk addition: Parallel Decoding Distillation (PDD) checkpoints of v5.

DeNA's Irodori-TTS-v5-Small-PDD-{4,2}step hold one velocity head per sampling step in the
last linear layer, with the guidance distilled into the weights (arXiv 2607.26004). The
number of steps is read from the shape of that layer.
"""

from __future__ import annotations

import math
from typing import Any

import torch

INTERVALS = 128


def pdd_steps(state: dict[str, Any], latent_dim: int) -> int:
    """The number of heads in a checkpoint; 0 for an ordinary RF or MeanFlow model."""
    weight = state.get("out_proj.weight")
    heads, rest = divmod(int(weight.shape[0]), int(latent_dim)) if weight is not None else (1, 0)
    return heads if rest == 0 and heads >= 2 and INTERVALS % heads == 0 else 0


def add_heads(model: Any, steps: int) -> None:
    model.out_proj = torch.nn.Linear(model.out_proj.in_features, steps * model.cfg.latent_dim)
    model.pdd_steps = steps


def time_grid(steps: int) -> list[float]:
    """Flow times from noise (1) to data (0): the official cosine grid at the block edges."""
    grid = [math.cos(index * math.pi / (2 * INTERVALS)) for index in range(INTERVALS + 1)]
    grid[0], grid[-1] = 1.0, 0.0
    return grid[:: INTERVALS // steps]


def sample_pdd(
    model: Any,
    conditions: Any,
    latent_mask: torch.Tensor,
    *,
    initial_noise: torch.Tensor | None = None,
    seed: int = 0,
    use_context_kv_cache: bool = True,
    step_callback: Any = None,
    **_rf_only: Any,
) -> torch.Tensor:
    """One conditional pass per head. Guidance and schedule options do not apply."""
    steps = int(model.pdd_steps)
    with torch.inference_mode():
        if initial_noise is None:
            from .rf import draw_initial_noise

            initial_noise, _, _ = draw_initial_noise(
                int(seed), (conditions.text.shape[0], latent_mask.shape[1], model.cfg.latent_dim),
                device=model.device, dtype=model.dtype,
            )
        x = initial_noise.to(device=model.device, dtype=torch.float32)
        context = model.project_context(conditions) if use_context_kv_cache else None
        times = torch.tensor(time_grid(steps), dtype=torch.float32, device=x.device)
        for index in range(steps):
            if step_callback is not None:
                step_callback(index, steps)
            out = model.velocity(
                x.to(model.dtype), times[index].expand(x.shape[0]).to(model.dtype),
                conditions, latent_mask, context_kv=context,
            )
            velocity = out.reshape(*x.shape[:2], steps, x.shape[2])[:, :, index].float()
            x = x + (times[index + 1] - times[index]) * velocity
        if step_callback is not None:
            step_callback(steps, steps)
        return x.to(model.dtype)
