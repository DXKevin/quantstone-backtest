from math import isclose

from quantstone_backtest.performance import performance_metrics


def test_performance_metrics_match_report_contract():
    rows = [
        {"net_value": 1.02, "benchmark_net_value": 1.01},
        {"net_value": 0.99, "benchmark_net_value": 1.00},
        {"net_value": 1.05, "benchmark_net_value": 1.02},
    ]
    trades = [
        {"side": "buy"},
        {"side": "sell", "realized_pnl": 10},
        {"side": "sell", "realized_pnl": -2},
    ]
    metrics = performance_metrics(rows, trades)
    assert isclose(metrics["total_return"], 0.05)
    assert isclose(metrics["benchmark_return"], 0.02)
    assert isclose(metrics["positive_day_rate"], 2 / 3)
    assert isclose(metrics["trade_win_rate"], 0.5)
    assert metrics["max_drawdown"] > 0
    assert metrics["annualized_volatility"] > 0
    assert metrics["tracking_error"] > 0
    assert all(key in metrics for key in ("alpha", "beta", "sharpe", "sortino", "information_ratio", "downside_risk"))


def test_performance_metrics_omit_benchmark_ratios_without_complete_benchmark():
    metrics = performance_metrics([{"net_value": 1.0}, {"net_value": 1.01}], [])
    assert "benchmark_return" not in metrics
    assert "alpha" not in metrics
    assert "trade_win_rate" not in metrics
