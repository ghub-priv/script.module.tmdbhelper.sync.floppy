"""Bounded, account-scoped single-flight cache for compact snapshots."""
from collections import OrderedDict
from concurrent.futures import Future
from threading import Lock
from time import monotonic


class CompactSnapshots:
    ttl = 30
    capacity = 16

    def __init__(self):
        self.lock = Lock()
        self.entries = OrderedDict()
        self.pending = {}

    def get(self, account, key, getter):
        key = (account, key)
        with self.lock:
            now = monotonic()
            for expired in [k for k, (stamp, _) in self.entries.items() if now - stamp >= self.ttl]:
                del self.entries[expired]
            if key in self.entries:
                self.entries.move_to_end(key)
                return self.entries[key][1]
            future = self.pending.get(key)
            leader = future is None
            if leader:
                future = self.pending[key] = Future()
        if not leader:
            return future.result()
        try:
            items = getter()
        except BaseException as exc:
            with self.lock:
                if self.pending.get(key) is future:
                    del self.pending[key]
            future.set_exception(exc)
            raise
        with self.lock:
            # A concurrent successful mutation detaches this flight. Existing
            # callers may finish, but it must not repopulate the cache.
            if self.pending.get(key) is future:
                del self.pending[key]
                self.entries[key] = (monotonic(), items)
                while len(self.entries) > self.capacity:
                    self.entries.popitem(last=False)
        future.set_result(items)
        return items

    def invalidate(self, account):
        with self.lock:
            for mapping in (self.entries, self.pending):
                for key in [k for k in mapping if k[0] == account]:
                    del mapping[key]


compact_snapshots = CompactSnapshots()
