from datetime import datetime
from types import SimpleNamespace

from quantstone_backtest.live_store import LiveWriter, daily_trade_totals


def test_live_writer_aggregates_incremental_trade_amounts(tmp_path):
    engine = SimpleNamespace(
        exchange=SimpleNamespace(fills=[]),
        position_history=[],
        logs=[],
        now=datetime(2026, 11, 2, 9, 30),
    )
    writer = LiveWriter(tmp_path)

    engine.exchange.fills.append({
        "timestamp": "2026-11-02T09:30:00+08:00", "side": "buy",
        "price": "10.50", "quantity": "100",
    })
    writer.flush(engine, force=True)
    engine.exchange.fills.extend([
        {"timestamp": "2026-11-02T15:00:00+08:00", "side": "sell", "price": "11", "quantity": "40"},
        {"timestamp": "2026-11-03T09:30:00+08:00", "side": "buy", "price": "9", "quantity": "20"},
    ])
    writer.flush(engine, force=True)

    assert daily_trade_totals(tmp_path) == [
        {"date": "2026-11-02", "buy": 1050.0, "sell": 440.0, "trade_count": 2},
        {"date": "2026-11-03", "buy": 180.0, "sell": 0.0, "trade_count": 1},
    ]
