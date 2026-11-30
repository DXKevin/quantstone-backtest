from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import datetime, time, timedelta
from inspect import signature
from math import sqrt
from statistics import fmean, pstdev
from types import MappingProxyType, SimpleNamespace

from .account import Account
from .matching import MatchingEngine
from .models import Bar, FeeModel, SHANGHAI, ZERO, decimal, display_shares, jsonable, money


class Context:
    """Trusted strategy API. Completed history and daily execution plans; account snapshots are copies."""

    def __init__(self, engine):
        self._engine = engine
        self.state = SimpleNamespace()
        self.symbols = tuple(engine.symbols)
        self.frequency = engine.frequency

    @property
    def now(self):
        return self._engine.now

    @property
    def portfolio(self):
        return deepcopy(self._engine.account.snapshot())

    def history(self, symbol, count=20, frequency=None):
        if not isinstance(count, int) or not 1 <= count <= 100_000:
            raise ValueError("历史窗口必须为 1 至 100000")
        frequency = frequency or self.frequency
        if frequency not in ("1d", self.frequency):
            raise ValueError("日线回测不能查询分钟行情")
        symbol = self._engine.ensure_symbol(symbol)
        return tuple(self._engine.history[(frequency, symbol)][-count:])

    def current(self, symbol, frequency=None):
        """Latest completed bar; daily plans cannot read the unfinished daily bar."""
        rows = self.history(symbol, 1, frequency)
        return rows[-1] if rows else None

    def set_fees(self, **parameters):
        if not self._engine.initializing or self._engine.exchange.orders:
            raise ValueError("费用仅可在 init 中、首次下单前设置")
        self._engine.account.fees = FeeModel(**parameters)

    def set_benchmark(self, symbol):
        if not self._engine.initializing or self._engine.exchange.orders:
            raise ValueError("基准指数仅可在 init 中设置")
        if self._engine.benchmark_symbol is not None:
            raise ValueError("基准指数只能设置一次")
        if self._engine.benchmark_loader is None:
            raise ValueError("当前运行环境未提供基准指数数据")
        self._engine.benchmark_symbol = str(symbol).strip().upper()
        rows = self._engine.benchmark_loader(self._engine.benchmark_symbol)
        self._engine.benchmark_closes = {row["date"]: decimal(row["close"]) for row in rows}
        prior = [day for day in self._engine.benchmark_closes if day < self._engine.start.isoformat()]
        if not prior:
            raise ValueError("基准缺少回测开始前的收盘价，无法计算首日收益")
        base = self._engine.benchmark_closes[max(prior)]
        if not base.is_finite() or base <= 0:
            raise ValueError("基准回测起点收盘价无效")
        self._engine.benchmark_base = base
        self._engine.benchmark_last = base

    def set_simulation_schedule(self, *, suggested_time="18:30", timezone="Asia/Shanghai"):
        """Declare the default schedule shown when creating a simulation account."""
        if not self._engine.initializing:
            raise ValueError("模拟盘建议运行时间仅可在 init 中设置")
        if self._engine.simulation_schedule is not None:
            raise ValueError("模拟盘建议运行时间只能设置一次")
        try:
            hour, minute = (int(part) for part in str(suggested_time).split(":"))
        except (TypeError, ValueError):
            raise ValueError("模拟盘建议运行时间必须使用 HH:MM") from None
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError("模拟盘建议运行时间必须使用 HH:MM")
        if timezone != "Asia/Shanghai":
            raise ValueError("A股模拟盘时区必须是 Asia/Shanghai")
        self._engine.simulation_schedule = {
            "suggested_time": f"{hour:02d}:{minute:02d}", "timezone": timezone,
        }

    def _require_trading_callback(self):
        if self._engine.active_callback != "handle_bar":
            raise ValueError("下单仅允许在 handle_bar 中执行；盘前/盘后请保存交易计划")

    def order(self, symbol, side, quantity, limit_price=None, *, price="open"):
        """Submit for the next available open; an optional limit still constrains that open."""
        self._require_trading_callback()
        if self._engine.finishing:
            raise ValueError("回测结束阶段不能下单")
        symbol = self._engine.ensure_symbol(symbol)
        reference = self._engine.last_prices.get(symbol)
        return self._engine.exchange.submit(
            symbol, side, quantity, self.now, reference, limit_price, price_type=price,
        )

    def order_all(self, symbol, side, *, price="open"):
        """Buy the maximum whole lots at the next open, or sell all sellable shares."""
        self._require_trading_callback()
        if self._engine.finishing:
            raise ValueError("回测结束阶段不能下单")
        symbol = self._engine.ensure_symbol(symbol)
        reference = self._engine.last_prices.get(symbol)
        return self._engine.exchange.submit_all(symbol, side, self.now, reference, price_type=price)

    def order_value(self, symbol, value, *, price="open"):
        """Buy whole lots within a fixed cash budget (fees included)."""
        self._require_trading_callback()
        if self._engine.finishing:
            raise ValueError("回测结束阶段不能下单")
        if price != "open":
            raise ValueError("预算买入仅支持 open")
        symbol = self._engine.ensure_symbol(symbol)
        return self._engine.exchange.submit_value(
            symbol, value, self.now, self._engine.last_prices.get(symbol),
        )

    def orders(self):
        return deepcopy(list(self._engine.exchange.orders.values()))

    def warn(self, message):
        entry = {"time": self.now.isoformat(), "message": str(message)[:4000]}
        self._engine.warning_sink(entry["message"], self.now)

    def log(self, message):
        self._engine.logs.append({"time": self.now.isoformat(), "message": str(message)[:4000]})
        self._engine.live_update()


class Engine:
    def __init__(self, bars: list[Bar], strategy, *, initial_cash=1_000_000, fees=None,
                 frequency="1d", sessions=None, start=None, end=None, symbols=None, progress=None,
                 data_loader=None, benchmark_loader=None):
        if frequency not in ("1d", "1m"):
            raise ValueError("频率必须是 1d 或 1m")
        self.frequency = frequency
        self.bars = sorted(bars, key=lambda b: (b.start, b.frequency, b.symbol))
        keys = [(b.frequency, b.symbol, b.start) for b in bars]
        if len(keys) != len(set(keys)):
            raise ValueError("行情存在重复 K 线")
        driving = [b for b in bars if b.frequency == frequency]
        if not driving and not (data_loader and start and end and sessions):
            raise ValueError("没有可用于回测的行情")
        self.start = start or min(b.start.date() for b in driving)
        self.end = end or max(b.start.date() for b in driving)
        if self.start > self.end:
            raise ValueError("开始日期晚于结束日期")
        self.sessions = sorted(set(d for d in (sessions or [b.start.date() for b in driving]) if self.start <= d <= self.end))
        if not self.sessions:
            raise ValueError("区间内无交易日")
        self.symbols = sorted(set(symbols or [b.symbol for b in driving]))
        self.strategy = strategy
        self.account = Account(initial_cash, fees)
        self.exchange = MatchingEngine(self.account)
        self.history = defaultdict(list)
        self.last_prices = {}
        self.live_update = lambda: None
        self.logs = []
        self.warnings = []
        self.warning_sink = lambda message, stamp: self.warnings.append({"time": stamp.isoformat(), "message": message})
        self.curve = []
        self.position_history = []
        # init runs before the first session. Use that actual trading date rather
        # than a configured start date that may be a weekend or market holiday.
        self.now = datetime.combine(self.sessions[0], time(9), SHANGHAI)
        self.context = Context(self)
        self.progress = progress or (lambda value: None)
        self.finishing = False
        self.initializing = False
        self.data_loader = data_loader
        self.benchmark_loader = benchmark_loader
        self.benchmark_symbol = None
        self.benchmark_closes = {}
        self.benchmark_base = None
        self.benchmark_last = None
        self.simulation_schedule = None
        self.loaded_symbols = {b.symbol for b in bars}
        self.events = defaultdict(lambda: defaultdict(lambda: {"open": {}, "close": []}))
        self.clock_closes = set()
        self.adjustments = defaultdict(dict)
        self.initial_bars = list(self.bars)
        self.bars = []
        self.active_callback = None
        self.daily_plan_phase = False
        self.legacy_handle_bar = False
        handler = getattr(strategy, "handle_bar", None)
        if handler:
            try:
                signature(handler).bind(self.context)
            except TypeError:
                signature(handler).bind(self.context, {})
                self.legacy_handle_bar = True

    def ingest(self, bars):
        """Cache past bars and schedule future events without exposing future OHLC."""
        sessions = set(self.sessions)
        for bar in sorted(bars, key=lambda b: (b.end, b.frequency, b.symbol)):
            if bar.frequency == "1d" and bar.adjustment_ratio != 1:
                existing = self.adjustments[bar.start.date()].get(bar.symbol)
                if existing is not None and existing != bar.adjustment_ratio:
                    raise ValueError("同一股票交易日存在冲突的复权比例")
                self.adjustments[bar.start.date()][bar.symbol] = bar.adjustment_ratio
            if bar.end <= self.now:
                self.history[(bar.frequency, bar.symbol)].append(bar)
                self.last_prices[bar.symbol] = bar.close
            elif bar.start.date() in sessions:
                self.events[bar.start.date()][bar.end]["close"].append(bar)
            if bar.start >= self.now and bar.start.date() in sessions and bar.frequency == self.frequency:
                self.events[bar.start.date()][bar.start]["open"][bar.symbol] = bar
        self.bars.extend(bars)

    def ensure_symbol(self, symbol):
        from .config import RunConfig
        symbol = RunConfig.symbols_supported([symbol])[0]
        if symbol not in self.loaded_symbols:
            if self.data_loader is None:
                raise ValueError(f"没有 {symbol} 的行情数据")
            bars = self.data_loader(symbol)
            keys = [(b.frequency, b.symbol, b.start) for b in bars]
            if len(keys) != len(set(keys)) or any(b.symbol != symbol for b in bars):
                raise ValueError("按需行情存在重复或股票代码不匹配")
            self.ingest(bars)
            self.loaded_symbols.add(symbol)
            self.symbols = sorted(self.loaded_symbols)
            self.context.symbols = tuple(self.symbols)  # Legacy informational view.
        self.validate_market(symbol)
        if self.daily_plan_phase:
            bar = self.events[self.now.date()][self.now]["open"].get(symbol)
            if bar is not None:
                self.last_prices[symbol] = bar.open
        return symbol

    def validate_market(self, symbol):
        data = getattr(self.data_loader, "__self__", None)
        if hasattr(data, "validate_day") and self.now.date() in self.sessions:
            held = symbol in self.account.positions and self.account.positions[symbol].quantity > 0
            state = data.validate_day(symbol, self.now.date(), held)
            if state == "inactive" and self.active_callback == "handle_bar":
                raise ValueError(f"{symbol} {self.now.date()} 不处于上市交易期间，禁止交易")

    def callback(self, name, *args):
        fn = getattr(self.strategy, name, None)
        if fn is not None:
            previous = self.active_callback
            self.active_callback = name
            try:
                fn(self.context, *args)
            finally:
                self.active_callback = previous
                self.live_update()

    def missing_execution_reason(self, symbol, timestamp):
        data = getattr(self.data_loader, "__self__", None)
        status = getattr(data, "status", None)
        if status is not None:
            return status.execution_unavailable_reason(symbol, timestamp)
        return "本次执行缺少有效行情，委托不顺延"

    def reports(self):
        count = 0
        while self.exchange.reports:
            kind, report = self.exchange.reports.popleft()
            self._record_execution_report(kind, report)
            self.callback("on_" + kind, deepcopy(report))
            count += 1
            if count > 10_000:
                raise RuntimeError("订单回调连续产生过多委托，请检查策略")

        self.live_update()

    def _record_execution_report(self, kind, report):
        """Write exchange activity to the audit log independently of strategy callbacks."""
        side = "买入" if report.side == "buy" else "卖出"
        if kind == "trade":
            amount = money(report.price * report.quantity)
            fee = sum(report.fees.values(), ZERO)
            message = (
                f"撮合成交：{side} {report.symbol} {display_shares(report.quantity)} 股，"
                f"成交价 {report.price} 元，成交金额 {amount} 元，费用 {fee} 元"
            )
            self.logs.append({"time": report.timestamp.isoformat(), "message": message})
            return
        labels = {"rejected": "撮合失败", "cancelled": "委托取消", "expired": "委托到期"}
        if kind == "order" and report.status in labels:
            quantity = "全仓" if report.sizing == "all_cash" and not report.quantity else f"{display_shares(report.quantity)} 股"
            message = f"{labels[report.status]}：{side} {report.symbol} {quantity}；原因：{report.reason or '未说明'}"
            timestamp = report.updated_at or report.created_at
            self.logs.append({"time": timestamp.isoformat(), "message": message})
            if report.status == "expired" and report.reason == "已确认停牌，本次委托未成交，不顺延":
                self.warning_sink(message, timestamp)

    def run(self, *, resume=False, checkpoint=None):
        events = self.events
        if not resume:
            self.ingest(self.initial_bars)
        for day in self.sessions:
            starts = [datetime.combine(day, time(9, 30), SHANGHAI)]
            if self.frequency == "1m":
                starts = [starts[0] + timedelta(minutes=i if i < 120 else i + 90) for i in range(240)]
            for stamp in starts:
                end = stamp + timedelta(minutes=1) if self.frequency == "1m" else stamp.replace(hour=15, minute=0)
                events[day][stamp]["clock_open"] = True
                events[day][end]
                self.clock_closes.add(end)
        if not resume:
            self.initializing = True
            try:
                self.callback("init")
            finally:
                self.initializing = False
        self.reports()
        for index, session in enumerate(self.sessions):
            self.now = datetime.combine(session, time(9), SHANGHAI)
            for symbol in sorted(self.loaded_symbols):
                self.validate_market(symbol)
            for symbol, ratio in sorted(self.adjustments[session].items()):
                action = self.exchange.apply_corporate_action(symbol, ratio, self.now)
                self.logs.append({
                    "time": self.now.isoformat(),
                    "message": (
                        f"复权调整 {symbol}：比例 {action['ratio']}，持股 "
                        f"{action['quantity_before']} → {action['quantity_after']}（分红再投资）"
                    ),
                })
            self.reports()
            self.account.new_session()
            self.callback("before_trading")
            self.reports()
            self.now = datetime.combine(session, time(9, 25), SHANGHAI)
            self.callback("before_open")
            self.reports()
            for timestamp, event in sorted(events[session].items()):
                self.now = timestamp
                closed = {}
                daily_closed = {bar.symbol: bar for bar in event["close"] if bar.frequency == "1d"}
                # Execute opening full-day plans before revealing completed bars.
                if timestamp.time() == time(15):
                    self.exchange.match(daily_closed, timestamp, price_type="vwap", missing_reason=self.missing_execution_reason)
                self.account.mark({s: b.close for s, b in daily_closed.items()})
                # Publish all completed frequencies before calling the driving callback.
                for bar in event["close"]:
                    self.history[(bar.frequency, bar.symbol)].append(bar)
                    self.last_prices[bar.symbol] = bar.close
                    if bar.frequency == self.frequency:
                        closed[bar.symbol] = bar
                self.reports()
                if self.frequency == "1m" and (closed or timestamp in self.clock_closes):
                    self.account.mark({s: b.close for s, b in closed.items()})
                    if self.legacy_handle_bar:
                        self.callback("handle_bar", MappingProxyType(closed))
                    else:
                        self.callback("handle_bar")
                    self.reports()
                if self.frequency == "1d" and timestamp.time() == time(9, 30):
                    self.daily_plan_phase = True
                    try:
                        self.last_prices.update({s: b.open for s, b in event["open"].items()})
                        previous = {symbol: rows[-1] for (frequency, symbol), rows in self.history.items()
                                    if frequency == "1d" and rows}
                        if self.legacy_handle_bar:
                            self.callback("handle_bar", MappingProxyType(previous))
                        else:
                            self.callback("handle_bar")
                    finally:
                        self.daily_plan_phase = False
                    self.reports()
                if event.get("clock_open") or event["open"]:
                    self.last_prices.update({s: b.open for s, b in event["open"].items()})
                    self.exchange.match(event["open"], timestamp, missing_reason=self.missing_execution_reason)
                    self.reports()
            self.now = datetime.combine(session, time(15, 1), SHANGHAI)
            self.exchange.expire(self.now, reason="当日执行窗口结束，未成交")
            self.reports()
            self.callback("after_trading")
            self.reports()
            snapshot = self.account.snapshot()
            point = {"date": session.isoformat(), "equity": snapshot["equity"], "net_value": snapshot["net_value"]}
            if self.benchmark_symbol:
                close = self.benchmark_closes.get(session.isoformat(), self.benchmark_last)
                if close is not None:
                    self.benchmark_last = close
                    benchmark_net_value = close / self.benchmark_base
                    point["benchmark_net_value"] = benchmark_net_value
                    point["excess_net_value"] = snapshot["net_value"] / benchmark_net_value
            self.curve.append(point)
            self.position_history.append({
                "date": session.isoformat(), "positions": snapshot["positions"],
                "equity": snapshot["equity"], "cash": snapshot["cash"],
                "total_pnl": snapshot["total_pnl"], "market_value": snapshot["market_value"],
            })
            self.progress({"completed": index + 1, "total": len(self.sessions), "date": session.isoformat(),
                           "equity_point": self.curve[-1]})
        if checkpoint:
            checkpoint(self)
        self.finishing = True
        self.exchange.expire(self.now)
        self.reports()
        self.callback("on_finish")
        snapshot = self.account.snapshot()
        peak = self.account.initial_cash
        drawdown = ZERO
        peak_index = trough_index = 0
        current_peak_index = 0
        for index, row in enumerate(self.curve):
            if row["equity"] > peak:
                peak, current_peak_index = row["equity"], index
            current_drawdown = (peak - row["equity"]) / peak
            if current_drawdown > drawdown:
                drawdown, peak_index, trough_index = current_drawdown, current_peak_index, index
        net_values = [float(row["net_value"]) for row in self.curve]
        daily_returns = [current / previous - 1 for previous, current in zip(net_values, net_values[1:]) if previous]
        periods = max(len(daily_returns), 1)
        total_return = snapshot["equity"] / self.account.initial_cash - 1
        annualized_return = (float(snapshot["net_value"]) ** (252 / periods) - 1) if self.curve else 0
        daily_volatility = pstdev(daily_returns) if len(daily_returns) > 1 else 0
        annualized_volatility = daily_volatility * sqrt(252)
        sharpe = fmean(daily_returns) / daily_volatility * sqrt(252) if daily_volatility else 0
        positive_days = sum(value > 0 for value in daily_returns)
        benchmark_return = (self.benchmark_last / self.benchmark_base - 1) if self.benchmark_base else None
        return jsonable({
            "warnings": self.warnings, "account": snapshot, "equity_curve": self.curve,
            "orders": list(self.exchange.orders.values()), "trades": self.exchange.fills,
            "logs": self.logs,
            "effective_fees": self.account.fees,
            "loaded_symbols": sorted(self.loaded_symbols),
            "position_history": self.position_history,
            "benchmark": {"symbol": self.benchmark_symbol} if self.benchmark_symbol else None,
            "simulation_schedule": self.simulation_schedule,
            "metrics": {
                "total_return": total_return,
                "annualized_return": annualized_return,
                "annualized_volatility": annualized_volatility,
                "sharpe": sharpe,
                "positive_day_rate": positive_days / len(daily_returns) if daily_returns else 0,
                "max_drawdown": drawdown,
                "max_drawdown_start": self.curve[peak_index]["date"] if self.curve else None,
                "max_drawdown_end": self.curve[trough_index]["date"] if self.curve else None,
                "trade_count": len(self.exchange.fills),
                "trading_days": len(self.curve),
                "benchmark_return": benchmark_return,
                "excess_return": (1 + total_return) / (1 + benchmark_return) - 1 if benchmark_return is not None else None,
            },
        })


def load_strategy(source: str):
    from .strategy_modules import configure_strategy_imports
    configure_strategy_imports()
    if len(source.encode()) > 200_000:
        raise ValueError("策略文件过大")
    namespace = {"__name__": "quantstone_strategy"}
    exec(compile(source, "strategy.py", "exec"), namespace)
    names = ("init", "before_trading", "before_open", "handle_bar", "after_trading", "on_order", "on_trade", "on_finish")
    if not any(callable(namespace.get(n)) for n in ("before_trading", "before_open", "handle_bar", "after_trading")):
        raise ValueError("策略至少需要定义一个盘前、行情或盘后回调")
    return SimpleNamespace(_namespace=namespace, **{n: namespace[n] for n in names if callable(namespace.get(n))})
