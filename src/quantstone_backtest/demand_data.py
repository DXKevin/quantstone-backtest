"""Internal per-run cache. Strategies do not manage subscriptions."""
import re
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

from .data import as_date, DAILY, LIMITS, FACTORS, CALENDAR, INDEX_DAILY, demo_benchmark, demo_data, sdk_data
from .data_quality import BASIC, SUSPEND, MarketStatus
from .shared_data import SharedDailyData
from .security_names import NAMECHANGE, SecurityNameResolver


class DemandData:
    def __init__(self, config, client=None, warning_sink=None):
        self.config, self.client = config, client
        self.daily_client = SharedDailyData(client) if config.source == "sdk" and config.frequency == "1d" else client
        self.warning_sink = warning_sink or (lambda message, day: None)
        self.status = MarketStatus(client, config.start, config.end, self.warn) if config.source == "sdk" else None
        self.cache = {}
        self.calendar = None
        self.bundle = self._read([])

    def prepare(self, progress=None, history_start=None):
        """Finish all internal daily SDK reads before any strategy callbacks."""
        if not isinstance(self.daily_client, SharedDailyData):
            return
        progress = progress or (lambda value: None)
        # Restored history already lives in the engine; bulk-read only the recent window.
        self.daily_client.symbol_fallback = history_start is not None
        start = self.config.start - timedelta(days=45)
        end = self.config.end
        tasks = [(label, lambda dataset=dataset: self.daily_client.preload(dataset, start, end))
                 for dataset, label in ((DAILY, "日K"), (LIMITS, "涨跌停"),
                                        (FACTORS, "复权因子"), (INDEX_DAILY, "基准指数"))]
        def basic():
            self.status.basic = {r["ts_code"]: r for r in self.client.read(BASIC).to_pylist()}
        def suspensions():
            rows = self.client.read(SUSPEND, start=self.config.start, end=end).to_pylist()
            for row in rows:
                self.status.suspensions.setdefault(row["ts_code"], []).append(row)
            self.status.suspensions_loaded = True
        tasks += [("上市状态", basic), ("停复牌", suspensions), ("证券名称", self.security_name_resolver)]
        progress({"stage": "loading", "completed": 0, "total": len(tasks)})
        with ThreadPoolExecutor(max_workers=4) as pool:
            pending = {pool.submit(task): label for label, task in tasks}
            for count, future in enumerate(as_completed(pending), 1):
                future.result()
                progress({"stage": "loading", "completed": count, "total": len(tasks),
                          "detail": pending[future]})

    def _read(self, symbols):
        c = self.config
        if symbols and hasattr(self, "history_start") and symbols[0] not in self.incremental_symbols:
            c = c.model_copy(update={"start": self.history_start})
        if c.source == "demo":
            return demo_data(c.start, c.end, symbols, c.frequency)
        if self.calendar is None:
            self.calendar = self.client.read(CALENDAR, exchange="SSE").to_pylist()
        return sdk_data(self.daily_client, c.start, c.end, symbols, c.frequency,
                        minute_label=c.minute_label, calendar=self.calendar)

    def load(self, symbol):
        if symbol in self.cache:
            return self.cache[symbol]
        c = self.config
        try:
            bundle = self._read([symbol])
        except Exception as exc:
            self.warn(f"{symbol} 数据加载失败：{exc}", c.start)
            raise
        self.cache[symbol] = bundle.bars
        skipped = self.bundle.metadata.get("skipped_0930_rows", 0) + bundle.metadata.get("skipped_0930_rows", 0)
        self.bundle.metadata.update(bundle.metadata)
        self.bundle.metadata["skipped_0930_rows"] = skipped
        if c.source == "sdk":
            self.bundle.metadata["note"] = (
                f"未复权行情；复权因子变化按分红再投资调整持股数量（允许小数股）。分钟标签={c.minute_label}，"
                f"跳过09:30记录 {skipped} 条；无逐笔流动性模拟。"
            )
        return bundle.bars

    def warn(self, message, day):
        self.warning_sink(message, day)

    def validate_day(self, symbol, day, held=False):
        if self.status:
            try:
                return self.status.validate(symbol, day, self.cache[symbol], self.config.frequency, held)
            except Exception as exc:
                self.warn(str(exc), day)
                raise

    def load_benchmark(self, symbol):
        symbol = str(symbol).strip().upper()
        if not re.fullmatch(r"\d{6}\.(?:SH|SZ|CSI)", symbol):
            raise ValueError(f"非法基准指数代码：{symbol}")
        c = self.config
        if c.source == "demo":
            return demo_benchmark(c.start, c.end, symbol)
        rows = self.daily_client.read(INDEX_DAILY, start=c.start - timedelta(days=45), end=c.end, ts_code=symbol).to_pylist()
        result = sorted(
            ({"date": str(row["trade_date"]), "close": str(row["close"])} for row in rows if row.get("close") is not None),
            key=lambda row: row["date"],
        )
        if c.simulation_id and not any(row["date"] == str(c.end) for row in result):
            raise ValueError(f"基准指数 {symbol} {c.end} 日线尚未更新，模拟盘暂停推进")
        if not result:
            raise ValueError(f"基准指数 {symbol} 在回测区间内没有日线数据")
        prior_days = [as_date(row["cal_date"]) for row in self.calendar or []
                      if row["is_open"] == 1 and as_date(row["cal_date"]) < c.start]
        if not prior_days or not any(row["date"] == max(prior_days).isoformat() for row in result):
            raise ValueError(f"基准指数 {symbol} 缺少回测开始前最后一个交易日收盘价，无法计算首日收益")
        self.bundle.metadata.setdefault("datasets", []).append(INDEX_DAILY)
        return result

    def security_name_resolver(self, symbols=None):
        if self.config.source != "sdk":
            return SecurityNameResolver()
        if not hasattr(self, "_name_resolver"):
            self._name_resolver = SecurityNameResolver(self.client.read(NAMECHANGE).to_pylist())
        datasets = self.bundle.metadata.setdefault("datasets", [])
        if NAMECHANGE not in datasets:
            datasets.append(NAMECHANGE)
        return self._name_resolver
