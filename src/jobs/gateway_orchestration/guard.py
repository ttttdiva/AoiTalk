"""Fail-closed admission for dispatcher-owned Gateway jobs."""
from .work_dispatcher_codex import worker_launch_guard, steer_guard

class DispatcherGuard:
    def launch(self, binding, launch_data):
        return worker_launch_guard(binding, launch_data)

    def steer(self, binding, metadata, *, require_running=True):
        return steer_guard(binding, metadata, require_running=require_running)


def job_steer(job_id, expected_turn_id, text, idempotency_key):
    from home_mcp_gateway.jobs import job_steer_internal
    return job_steer_internal(job_id, expected_turn_id, text, idempotency_key, guard=DispatcherGuard())


def job_steer_status(job_id, idempotency_key):
    from home_mcp_gateway.jobs import job_steer_status_internal
    return job_steer_status_internal(job_id, idempotency_key, guard=DispatcherGuard())
