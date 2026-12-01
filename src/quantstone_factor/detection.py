"""Factor predictive diagnostics: forward Rank IC and daily quantile portfolios."""
from collections import defaultdict
from datetime import date
import math
import statistics


def _day(value):
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def _ranks(values):
    """One-based average ranks with stable tie handling."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    result = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start + 1
        while end < len(order) and values[order[end]] == values[order[start]]:
            end += 1
        rank = (start + 1 + end) / 2
        for position in order[start:end]:
            result[position] = rank
        start = end
    return result


def _correlation(left, right):
    if len(left) < 2:
        return None
    a, b = _ranks(left), _ranks(right)
    mean_a, mean_b = statistics.fmean(a), statistics.fmean(b)
    covariance = sum((x-mean_a)*(y-mean_b) for x,y in zip(a,b))
    variance_a = sum((x-mean_a)**2 for x in a)
    variance_b = sum((y-mean_b)**2 for y in b)
    denominator = math.sqrt(variance_a*variance_b)
    return covariance/denominator if denominator else None


def _return(prices, symbol, start, end):
    first, last = prices.get((symbol, start)), prices.get((symbol, end))
    if first is None or last is None or first <= 0 or last <= 0:
        return None
    return last/first-1


def calculate(factors, calendar, prices, *, horizon=20, groups=10):
    """Calculate diagnostics from factor tuples and adjusted-close price mapping.

    factors: iterable of (day, symbol, value), with at most one selected observation
    timestamp per symbol/day. prices: (symbol, day) -> positive adjusted close.
    """
    if horizon < 1:
        raise ValueError('预测周期必须为正整数')
    if groups < 2 or groups > 20:
        raise ValueError('分组数必须在2到20之间')
    calendar = sorted(set(map(_day, calendar)))
    location = {day:index for index,day in enumerate(calendar)}
    sections = defaultdict(list)
    for day, symbol, value in factors:
        if value is not None and math.isfinite(float(value)):
            sections[_day(day)].append((str(symbol), float(value)))

    ic, group_returns = [], []
    excluded_horizon = excluded_prices = 0
    for day in sorted(sections):
        position = location.get(day)
        if position is None or position + 1 >= len(calendar):
            continue
        one_day = calendar[position+1]
        horizon_day = calendar[position+horizon] if position+horizon < len(calendar) else None
        pairs = []
        if horizon_day:
            for symbol, value in sections[day]:
                future = _return(prices, symbol, day, horizon_day)
                if future is None:
                    excluded_prices += 1
                else:
                    pairs.append((symbol, value, future))
            value = _correlation([r[1] for r in pairs], [r[2] for r in pairs])
            if value is not None:
                ic.append(dict(date=str(day), value=value, samples=len(pairs)))
        else:
            excluded_horizon += len(sections[day])

        daily = []
        for symbol, value in sections[day]:
            future = _return(prices, symbol, day, one_day)
            if future is not None:
                daily.append((symbol, value, future))
        daily.sort(key=lambda row: (row[1], row[0]))
        buckets = [[] for _ in range(groups)]
        for index, row in enumerate(daily):
            # Equal-count ranks; each security belongs to exactly one group.
            buckets[min(groups-1, index*groups//len(daily))].append(row[2])
        if daily:
            group_returns.append(dict(date=str(day), samples=len(daily),
                returns=[statistics.fmean(bucket) if bucket else None for bucket in buckets]))

    if not ic:
        raise ValueError(f'没有可计算的未来{horizon}日 Rank IC；请扩大因子区间并确认后续行情已更新')
    values = [row['value'] for row in ic]
    mean = statistics.fmean(values)
    std = statistics.pstdev(values)
    direction = 1 if mean >= 0 else -1
    cumulative, total = [], 0.0
    for row in ic:
        total += direction*row['value']
        cumulative.append(dict(date=row['date'], value=total))

    net_values = [1.0]*groups
    curves = []
    for row in group_returns:
        for i, value in enumerate(row['returns']):
            if value is not None and value > -1:
                net_values[i] *= 1+value
        curves.append(dict(date=row['date'], values=list(net_values)))
    periods = len(group_returns)
    annualized = [value**(252/periods)-1 if periods and value > 0 else None for value in net_values]
    return dict(
        horizon=horizon, groups=groups, direction=direction,
        mean_ic=mean, ic_std=std, icir=mean/std if std else None,
        positive_ratio=sum(value > 0 for value in values)/len(values),
        observations=len(ic), excluded_horizon=excluded_horizon,
        excluded_prices=excluded_prices, ic=ic, cumulative_ic=cumulative,
        group_returns=group_returns, group_curves=curves,
        group_annualized=annualized,
    )
