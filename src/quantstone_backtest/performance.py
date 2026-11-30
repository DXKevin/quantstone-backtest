"""Performance metrics shared by report exports.

The browser keeps an equivalent TypeScript implementation so old completed runs
can be rendered without rewriting their stored result snapshots.
"""

from __future__ import annotations

from math import isfinite, sqrt
from statistics import fmean
from typing import Any, Mapping, Sequence


def _variance(values: Sequence[float]) -> float:
    average = fmean(values)
    return fmean((value - average) ** 2 for value in values)


def performance_metrics(
    rows: Sequence[Mapping[str, Any]], trades: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, float | None]:
    """Calculate the metrics displayed in the report performance strip."""
    if not rows:
        return {}
    try:
        values = [float(row["net_value"]) for row in rows]
    except (KeyError, TypeError, ValueError):
        return {}
    if any(not isfinite(value) or value < 0 for value in values):
        return {}
    previous = 1.0
    returns: list[float] = []
    for value in values:
        if previous == 0:
            return {}
        returns.append(value / previous - 1)
        previous = value
    if any(not isfinite(value) for value in returns):
        return {}

    average = fmean(returns)
    volatility = sqrt(_variance(returns))
    downside = sqrt(fmean(min(value, 0) ** 2 for value in returns))
    annualized_return = values[-1] ** (252 / len(rows)) - 1
    peak, max_drawdown = 1.0, 0.0
    for value in values:
        peak = max(peak, value)
        max_drawdown = max(max_drawdown, 1 - value / peak)
    result: dict[str, float | None] = {
        "total_return": values[-1] - 1,
        "annualized_return": annualized_return if isfinite(annualized_return) else None,
        "max_drawdown": max_drawdown,
        "positive_day_rate": sum(value > 0 for value in returns) / len(returns),
        "downside_risk": downside * sqrt(252),
        "sortino": average / downside * sqrt(252) if downside > 0 else None,
        "annualized_volatility": volatility * sqrt(252) if len(returns) > 1 else None,
        "sharpe": average / volatility * sqrt(252) if len(returns) > 1 and volatility > 0 else None,
    }
    if trades is not None:
        sells = [trade for trade in trades if trade.get("side") == "sell"]
        try:
            realized = [float(trade["realized_pnl"]) for trade in sells]
        except (KeyError, TypeError, ValueError):
            realized = []
        if sells and len(realized) == len(sells) and all(isfinite(value) for value in realized):
            result["trade_win_rate"] = sum(value > 0 for value in realized) / len(realized)

    try:
        benchmark = [float(row["benchmark_net_value"]) for row in rows]
    except (KeyError, TypeError, ValueError):
        return result
    if any(not isfinite(value) or value <= 0 for value in benchmark):
        return result
    previous = 1.0
    benchmark_returns = []
    for value in benchmark:
        benchmark_returns.append(value / previous - 1)
        previous = value
    benchmark_annualized = benchmark[-1] ** (252 / len(rows)) - 1
    result["benchmark_return"] = benchmark[-1] - 1
    result["benchmark_annualized_return"] = benchmark_annualized if isfinite(benchmark_annualized) else None
    if len(rows) < 2:
        return result

    benchmark_average = fmean(benchmark_returns)
    benchmark_variance = _variance(benchmark_returns)
    if benchmark_variance > 0:
        covariance = fmean(
            (value - average) * (benchmark_returns[index] - benchmark_average)
            for index, value in enumerate(returns)
        )
        beta = covariance / benchmark_variance
        result["beta"] = beta
        result["alpha"] = (average - beta * benchmark_average) * 252
    active_returns = [value - benchmark_returns[index] for index, value in enumerate(returns)]
    tracking_error = sqrt(_variance(active_returns))
    result["tracking_error"] = tracking_error * sqrt(252)
    result["information_ratio"] = (
        fmean(active_returns) / tracking_error * sqrt(252) if tracking_error > 0 else None
    )
    return result
