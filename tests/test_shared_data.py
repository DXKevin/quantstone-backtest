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
            return pa.table({"ts_code": ["000001.SZ", "300001.SZ"], "close": [10, 20], "trade_date": ["2026-01-05", "2026-02-05"]})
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
    assert len(client.calls) == 1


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


def test_preloaded_index_subranges_and_unknown_symbols_never_read_again():
    from quantstone_backtest.data import INDEX_DAILY
    class Client:
        def read(self, *args, **kwargs):
            return pa.table({"ts_code": ["B", "A", "A"],
                             "trade_date": ["2026-01-02", "2026-01-03", "2026-01-01"],
                             "close": [20, 13, 11]})
    client = Client()
    cached = SharedDailyData(client)
    cached.preload(INDEX_DAILY, "2026-01-01", "2026-01-31")
    def forbidden(*args, **kwargs):
        raise AssertionError("SDK read during replay")
    client.read = forbidden
    rows = cached.read(INDEX_DAILY, start="2026-01-02", end="2026-01-04", ts_code="A").to_pylist()
    assert [row["close"] for row in rows] == [13]
    assert cached.read(INDEX_DAILY, start="2026-01-01", end="2026-01-31", ts_code="missing").num_rows == 0


def test_daily_prepare_finishes_sdk_reads_before_dynamic_stock_access():
    from datetime import date
    from quantstone_backtest.config import RunConfig
    from quantstone_backtest.demand_data import DemandData
    from quantstone_backtest.data import CALENDAR, FACTORS, LIMITS, INDEX_DAILY
    from quantstone_backtest.data_quality import BASIC, SUSPEND
    from quantstone_backtest.security_names import NAMECHANGE
    day = date(2026, 1, 5)
    symbol = "000001.SZ"
    class Client:
        forbidden = False
        def read(self, dataset, **kwargs):
            assert not self.forbidden, f"SDK requested during replay: {dataset}"
            rows = {
                CALENDAR: [{"cal_date": date(2025, 12, 31), "is_open": 1}, {"cal_date": day, "is_open": 1}],
                DAILY: [{"ts_code": symbol, "trade_date": day, "open": 10, "high": 11,
                         "low": 9, "close": 10, "vol": 100, "amount": 100}],
                LIMITS: [{"ts_code": symbol, "trade_date": day, "up_limit": 11, "down_limit": 9}],
                FACTORS: [{"ts_code": symbol, "trade_date": day, "adj_factor": 1}],
                INDEX_DAILY: [{"ts_code": "000300.SH", "trade_date": date(2025, 12, 31), "close": 4000},
                              {"ts_code": "000300.SH", "trade_date": day, "close": 4040}],
                BASIC: [{"ts_code": symbol, "list_date": date(1991, 4, 3)}],
                SUSPEND: [], NAMECHANGE: [],
            }
            return pa.Table.from_pylist(rows[dataset])
    client = Client()
    config = RunConfig(strategy="def init(c): pass", source="sdk", start=day, end=day)
    data = DemandData(config, client)
    events = []
    data.prepare(events.append)
    client.forbidden = True
    assert events[-1]["completed"] == events[-1]["total"] == 7
    assert len(data.load(symbol)) == 1
    data.validate_day(symbol, day)
    assert data.load_benchmark("000300.SH")[0]["close"] == "4000"
    data.security_name_resolver()


def test_incremental_preload_is_bounded_and_new_symbol_history_is_scoped():
    from datetime import date, timedelta
    from types import SimpleNamespace
    from quantstone_backtest.config import RunConfig
    from quantstone_backtest.demand_data import DemandData
    from quantstone_backtest.data import FACTORS, LIMITS, INDEX_DAILY
    calls = []
    class Client:
        def read(self, dataset, **kwargs):
            calls.append((dataset, kwargs))
            return pa.table({'ts_code': [], 'trade_date': []})
    data = DemandData.__new__(DemandData)
    data.config = RunConfig(strategy='def init(c): pass', source='sdk', start='2026-12-01', end='2026-12-01')
    data.client = Client()
    data.daily_client = SharedDailyData(data.client)
    data.status = SimpleNamespace(basic={}, suspensions={})
    data.security_name_resolver = lambda: None
    data.prepare(history_start=date(2020, 1, 1))
    market = [kwargs for dataset, kwargs in calls if dataset in {DAILY, FACTORS, LIMITS, INDEX_DAILY}]
    assert len(market) == 4
    assert all(k['start'] == date(2026, 12, 1)-timedelta(days=45) for k in market)
    data.daily_client.read(DAILY, start=date(2019, 11, 17), end=date(2026, 12, 1), ts_code='000001.SZ')
    assert calls[-1][1]['ts_code'] == '000001.SZ'
    assert len(data.daily_client.tables) == 4
