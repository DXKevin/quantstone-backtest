from concurrent.futures import ThreadPoolExecutor
import pytest
pa = pytest.importorskip("pyarrow")

from quantstone_backtest.shared_data import SharedDailyData
from quantstone_backtest.data import DAILY
from quantstone_backtest.data_quality import MarketStatus


def test_shared_daily_range_read_once_and_symbol_isolation():
    class Client:
        def __init__(self): self.calls = []
        def read(self, dataset, **kwargs):
            self.calls.append((dataset, kwargs))
            return pa.table({"ts_code": ["000001.SZ", "300001.SZ"], "close": [10, 20]})
    client = Client()
    cached = SharedDailyData(client)
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(lambda symbol: cached.read(DAILY, start="2026-01-01", end="2026-12-31", ts_code=symbol).to_pylist(),
                             ["000001.SZ", "300001.SZ", "000001.SZ"]))
    assert len(client.calls) == 1
    assert [row[0]["close"] for row in rows] == [10, 20, 10]
    assert "ts_code" not in client.calls[0][1]
    assert cached.read(DAILY, start="2026-01-01", end="2026-12-31", ts_code="300002.SZ").num_rows == 0
    cached.read(DAILY, start="2026-02-01", end="2026-12-31", ts_code="000001.SZ")
    assert len(client.calls) == 2


def test_suspensions_shared_without_cross_symbol_leakage():
    from datetime import date
    class Client:
        calls = 0
        def read(self, *args, **kwargs):
            self.calls += 1
            return pa.Table.from_pylist([{"ts_code": "000001.SZ", "trade_date": date(2026, 1, 5),
                                         "suspend_type": "S", "suspend_timing": None}])
    client = Client()
    status = MarketStatus(client, date(2026, 1, 1), date(2026, 1, 31), lambda *args: None)
    assert status.suspension("000001.SZ", date(2026, 1, 5))[0]
    assert not status.suspension("300001.SZ", date(2026, 1, 5))[0]
    assert client.calls == 1
