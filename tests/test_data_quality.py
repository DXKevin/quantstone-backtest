from datetime import date, time

import pytest

from quantstone_backtest.data_quality import MarketStatus
from quantstone_backtest.data import demo_data
from quantstone_backtest.config import RunConfig
from quantstone_backtest.storage import write_json, read_json
from quantstone_backtest.worker import run

DAY = date(2026, 11, 2)
SYMBOL = "000001.SZ"


def status(rows=()):
    warnings = []
    value = MarketStatus(None, DAY, DAY, lambda message, day: warnings.append(message))
    value.basic = {SYMBOL: {"list_date": "1991-04-03"}}
    value.suspensions[SYMBOL] = list(rows)
    return value, warnings


def halt(timing=None, kind="S"):
    return dict(trade_date=DAY, suspend_type=kind, suspend_timing=timing)


def test_missing_daily_needs_explicit_suspension():
    value, warnings = status()
    with pytest.raises(ValueError, match="无明确全天停牌"):
        value.validate(SYMBOL, DAY, [], "1d")
    assert not warnings


def test_full_suspension_allowed_once_and_conflicting_prices_fail():
    value, warnings = status([halt()])
    value.validate(SYMBOL, DAY, [], "1d", held=True)
    value.validate(SYMBOL, DAY, [], "1d", held=True)
    assert len(warnings) == 1
    value, _ = status([halt()])
    with pytest.raises(ValueError, match="行情冲突"):
        value.validate(SYMBOL, DAY, demo_data(DAY, DAY, [SYMBOL], "1d").bars, "1d")


@pytest.mark.parametrize("rows", [[halt(kind="R")], [halt(), halt(kind="R")], [halt("10:00-10:30")]])
def test_resume_or_partial_halt_does_not_prove_full_day(rows):
    value, _ = status(rows)
    with pytest.raises(ValueError, match="无明确全天停牌"):
        value.validate(SYMBOL, DAY, [], "1d")


def test_partial_halt_covers_only_declared_minutes():
    bars = demo_data(DAY, DAY, [SYMBOL], "1m").bars
    filtered = [b for b in bars if b.frequency != "1m" or not time(10) <= b.start.time() < time(10, 30)]
    value, warnings = status([halt("10:00:00-10:30:00")])
    value.validate(SYMBOL, DAY, filtered, "1m", held=True)
    assert len(warnings) == 1
    value, _ = status([halt("10:00-10:29")])
    with pytest.raises(ValueError, match="10:29"):
        value.validate(SYMBOL, DAY, filtered, "1m")


@pytest.mark.parametrize("timing", ["unknown", "10:30-10:00"])
def test_ambiguous_halt_fails(timing):
    value, _ = status([halt(timing)])
    with pytest.raises(ValueError, match="停牌时段"):
        value.validate(SYMBOL, DAY, [], "1d")


def test_listing_boundaries_and_held_delisting():
    value, _ = status()
    value.basic[SYMBOL]["list_date"] = "2026-11-03"
    assert value.validate(SYMBOL, DAY, [], "1d") == "inactive"
    value.basic[SYMBOL] = {"list_date": "1991-04-03", "delist_date": DAY}
    with pytest.raises(ValueError, match="退出/估值规则"):
        value.validate(SYMBOL, DAY, [], "1d", held=True)


def test_warning_is_persisted_even_when_strategy_fails(tmp_path):
    config = RunConfig(source="demo", start=DAY, end=DAY, strategy='def handle_bar(c):\n    c.warn("数据异常测试")\n    raise ValueError("停止")')
    write_json(tmp_path / "config.json", config.model_dump(mode="json"))
    with pytest.raises(ValueError, match="停止"):
        run(tmp_path)
    assert "数据异常测试" in (tmp_path / "warning.log").read_text()
    assert not (tmp_path / "result.json").exists()


def test_warning_result_and_nontrading_initialization(tmp_path):
    config = RunConfig(source="demo", start="2026-11-01", end=DAY, strategy='def init(c):\n    c.warn("检查提示")\ndef handle_bar(c):\n    pass')
    write_json(tmp_path / "config.json", config.model_dump(mode="json"))
    run(tmp_path)
    result = read_json(tmp_path / "result.json")
    assert len(result["warnings"]) == 1
    assert result["warnings"][0]["message"] == "检查提示"


def test_suspended_position_keeps_value_and_does_not_fill():
    from quantstone_backtest.demand_data import DemandData
    from quantstone_backtest.engine import Engine, load_strategy
    following = date(2026, 11, 3)
    bars = demo_data(DAY, DAY, [SYMBOL], "1d").bars
    data = DemandData.__new__(DemandData)
    data.config = RunConfig(source="sdk", start=DAY, end=following, strategy="def handle_bar(c): pass")
    data.cache = {SYMBOL: bars}
    data.warning_sink = lambda *args: None
    value, warnings = status([dict(trade_date=following, suspend_type="S", suspend_timing=None)])
    data.status = value
    strategy = load_strategy('def handle_bar(c):\n    c.order("000001.SZ", "buy" if c.now.day == 2 else "sell", 100)')
    engine = Engine(bars, strategy, initial_cash=100000, frequency="1d",
                    sessions=[DAY, following], start=DAY, end=following,
                    symbols=[SYMBOL], data_loader=data.load)
    result = engine.run()
    assert len(result["trades"]) == 1
    assert result["equity_curve"][0]["equity"] == result["equity_curve"][1]["equity"]
    assert len(warnings) == 1


def test_query_only_halt_is_silent_but_later_holding_warns_once():
    value, warnings = status([halt()])
    value.validate(SYMBOL, DAY, [], "1d")
    value.validate(SYMBOL, DAY, [], "1d")
    assert warnings == []
    value.validate(SYMBOL, DAY, [], "1d", held=True)
    value.validate(SYMBOL, DAY, [], "1d", held=True)
    assert len(warnings) == 1
    assert "持仓停牌" in warnings[0]
    assert "委托" not in warnings[0]


def test_suspended_buy_reports_actual_failed_order():
    from quantstone_backtest.demand_data import DemandData
    from quantstone_backtest.engine import Engine, load_strategy
    bars = [b for b in demo_data(DAY, DAY, [SYMBOL], "1d").bars if b.start.date() < DAY]
    data = DemandData.__new__(DemandData)
    data.config = RunConfig(source="sdk", start=DAY, end=DAY, strategy="def handle_bar(c): pass")
    data.cache = {SYMBOL: bars}
    data.warning_sink = lambda *args: None
    data.status, warnings = status([halt()])
    engine = Engine(bars, load_strategy('def handle_bar(c):\n    c.order("000001.SZ", "buy", 100)'),
                    sessions=[DAY], start=DAY, end=DAY, data_loader=data.load)
    result = engine.run()
    assert warnings == []  # No holding warning for a stock we never bought.
    assert result["trades"] == []
    assert "已确认停牌" in result["orders"][0]["reason"]
    assert len(result["warnings"]) == 1
    assert "买入 000001.SZ" in result["warnings"][0]["message"]
    assert "未成交" in result["warnings"][0]["message"]


def test_intraday_halt_reason_only_applies_during_halt():
    from datetime import datetime
    from quantstone_backtest.models import SHANGHAI
    value, _ = status([halt("10:00-10:30")])
    inside = datetime.combine(DAY, time(10, 5), SHANGHAI)
    resumed = datetime.combine(DAY, time(10, 30), SHANGHAI)
    assert "已确认停牌" in value.execution_unavailable_reason(SYMBOL, inside)
    assert "已确认停牌" not in value.execution_unavailable_reason(SYMBOL, resumed)
