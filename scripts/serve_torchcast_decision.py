"""Authenticated loopback wrapper for the pinned upstream Torchcast engine."""
import argparse
import hmac
import os
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path

if __package__:
    from .torchcast_kernels import RELATIVE_ROOT, activate_overlay, bind_forward_kernels, decision_difference
else:
    from torchcast_kernels import RELATIVE_ROOT, activate_overlay, bind_forward_kernels, decision_difference

MODEL = "torchcast-decision-4b-v1.3"
MAX_BODY = 48_000


def authenticated_handler(upstream, key):
    class Handler(upstream):
        def authorized(self):
            if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + key):
                self.fail(401, "unauthorized")
                return False
            return True

        def do_GET(self):
            if self.authorized():
                super().do_GET()

        def do_POST(self):
            if not self.authorized():
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if not 0 < length <= MAX_BODY:
                self.fail(413, "invalid request size")
                return
            super().do_POST()

    return Handler


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from src.runtime_paths import HOME_ROOT

    parser = argparse.ArgumentParser()
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--kernel-root", type=Path,
                        default=HOME_ROOT / RELATIVE_ROOT)
    parser.add_argument("--no-fast-kernels", action="store_true")
    args = parser.parse_args()
    key = os.environ.pop("AOITALK_TORCHCAST_KEY")
    if not key:
        raise ValueError("Missing loopback token")
    # The pinned, verified package is colocated with the weights. No remote code
    # or network fetching is required after installation.
    sys.path.insert(0, str(args.model_dir.resolve()))
    # Import once before Transformers can catch a partial initialization
    # failure and retry it, obscuring the underlying exception.
    fast = not args.no_fast_kernels and activate_overlay(args.kernel_root)
    import torch._dynamo  # noqa: F401
    from torchcast_decision.model import TorchcastDecision
    from torchcast_decision.server import make_handler, SAMPLE_STATE, SAMPLE_QUESTIONS
    if fast:
        from transformers.models.qwen3_5 import modeling_qwen3_5
        from fla.modules.conv import causal_conv1d
        from fla.ops.gated_delta_rule import chunk_gated_delta_rule
        use_fast, use_reference = bind_forward_kernels(
            modeling_qwen3_5, causal_conv1d, chunk_gated_delta_rule)
        use_fast()
    engine = TorchcastDecision(str(args.model_dir), device="cuda", images=False,
                               graphs=os.environ.get("TC_GRAPHS", "0") == "1",
                               max_batch_tokens=8192)
    answers, _ = engine.decide(SAMPLE_STATE, SAMPLE_QUESTIONS)
    if fast:
        use_reference()
        try:
            reference, _ = engine.decide(SAMPLE_STATE, SAMPLE_QUESTIONS)
            diff = decision_difference(answers, reference)
            if diff > .035:
                raise ValueError(f"Fast-kernel probability drift {diff:.6f}")
        finally:
            use_fast()
        print(f"Fast-kernel parity check PASS (max probability delta={diff:.6f})", flush=True)
    if engine.graphs and engine.graph_check(SAMPLE_STATE, SAMPLE_QUESTIONS) > 0.02:
        engine.graphs = {}
    upstream = make_handler(engine, MODEL, engine.release_date)

    Handler = authenticated_handler(upstream, key)

    print(f"Ready: {MODEL}, fast_kernels={engine.fast_kernels}, cuda_graphs={len(engine.graphs)}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
