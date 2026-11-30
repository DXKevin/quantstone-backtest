"""Per-run Arrow cache for date-partitioned daily datasets.

Read each date range once, then select symbols locally. No files or strategy
factor inputs are copied; only the engine's internal reader uses this cache.
"""
import threading

from .data import DAILY, FACTORS, LIMITS


class SharedDailyData:
    def __init__(self, client):
        self.client = client
        self.tables = {}
        self.locks = {}
        self.guard = threading.Lock()

    def read(self, dataset, *, start=None, end=None, **filters):
        symbol = filters.get("ts_code")
        if dataset not in {DAILY, FACTORS, LIMITS} or set(filters) != {"ts_code"} or not isinstance(symbol, str):
            return self.client.read(dataset, start=start, end=end, **filters)
        import pyarrow.compute as pc
        key = dataset, start, end
        with self.guard:
            lock = self.locks.setdefault(key, threading.Lock())
        with lock:
            if key not in self.tables:
                self.tables[key] = self.client.read(dataset, start=start, end=end)
            table = self.tables[key]
        return table.filter(pc.equal(table["ts_code"], symbol))
