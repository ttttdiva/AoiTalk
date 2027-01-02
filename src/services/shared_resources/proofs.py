"""Conservative, local process completion observations for the resource ledger."""

import psutil


def process_status(evidence):
    """Return completion and currently observable descendants, keyed by identity.

    PID reuse must never make a different process part of this execution.
    Access failures are inconclusive, rather than evidence of completion.
    """
    pending = list(evidence.get("processes", []))
    seen = {(p["pid"], p["create_time"]) for p in pending}
    active = False
    unknown = False
    for identity in pending:
        try:
            process = psutil.Process(identity["pid"])
            if abs(process.create_time() - identity["create_time"]) > 0.001:
                continue
            if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                active = True
                for child in process.children(recursive=True):
                    key = (child.pid, child.create_time())
                    if key not in seen:
                        seen.add(key)
                        pending.append({"pid": key[0], "create_time": key[1]})
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, psutil.Error, OSError):
            unknown = True
    return not active and not unknown and bool(pending), pending


def owned_tree_status(evidence):
    """Consult only internally recorded OS-owned tree identities."""
    from .process_tree import observe_job
    identities = evidence.get("owned_jobs")
    if not identities:
        return None
    results = [observe_job(identity) for identity in identities]
    if any(result is False for result in results):
        return False
    return True if all(result is True for result in results) else None
