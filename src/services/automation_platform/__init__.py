"""Quota evidence arrives on the provider loop. Only the personal runtime listens."""
from weakref import WeakSet

quota_listeners = WeakSet()


def quota_changed(statuses):
    for clock in list(quota_listeners):
        if not clock.loop.is_closed():
            clock.loop.call_soon_threadsafe(clock.quota, statuses.copy())
