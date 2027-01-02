"""Bounded idle sockets for the guarded, anonymous HTTP transport."""
import asyncio
import select
import ssl
import threading
import time
import weakref


class _IdleConnections:
    def __init__(self, *, idle_seconds=5.0, max_idle=16):
        self._idle_seconds = idle_seconds
        self._max_idle = max_idle
        self._lock = threading.Lock()
        self._idle = {}
        self._closed = False
        self._timer = None

    def take(self, key):
        with self._lock:
            self._expire()
            entry = self._idle.pop(key, None)
        if entry is None:
            return None
        _, sock = entry
        try:
            # A socket ready to read before the new request has data or EOF
            # from the old exchange. TLS can also hold decrypted data.
            pending = isinstance(sock, ssl.SSLSocket) and sock.pending()
            if not pending and not any(select.select([sock], [], [sock], 0)):
                return sock
        except (OSError, ValueError):
            pass
        sock.close()
        return None

    def put(self, key, sock):
        with self._lock:
            if self._closed:
                sock.close()
                return
            self._expire()
            previous = self._idle.pop(key, None)
            if previous is not None:
                previous[1].close()
            elif len(self._idle) >= self._max_idle:
                self._idle.pop(next(iter(self._idle)))[1].close()
            self._idle[key] = time.monotonic() + self._idle_seconds, sock

    def _expire(self):
        now = time.monotonic()
        while self._idle:
            key = next(iter(self._idle))
            expires, sock = self._idle[key]
            if expires > now:
                break
            del self._idle[key]
            sock.close()

    def schedule_cleanup(self):
        # Called on the event loop after the synchronous transport returns.
        with self._lock:
            self._expire()
            if self._idle and (self._timer is None or self._timer() is None):
                expires, _ = next(iter(self._idle.values()))
                delay = max(0, expires - time.monotonic())
                timer = asyncio.get_running_loop().call_later(delay, self._cleanup)
                self._timer = weakref.ref(timer)

    def _cleanup(self):
        self._timer = None
        self.schedule_cleanup()

    def close(self):
        with self._lock:
            self._closed = True
            timer = self._timer() if self._timer is not None else None
            if timer is not None:
                timer.cancel()
            self._timer = None
            for _, sock in self._idle.values():
                sock.close()
            self._idle.clear()


_pools = weakref.WeakKeyDictionary()
_pools_lock = threading.Lock()


def current_idle_connections():
    loop = asyncio.get_running_loop()
    with _pools_lock:
        pool = _pools.get(loop)
        if pool is None:
            pool = _IdleConnections()
            _pools[loop] = pool
        return pool


def close_idle_connections():
    loop = asyncio.get_running_loop()
    with _pools_lock:
        pool = _pools.pop(loop, None)
    if pool is not None:
        pool.close()
