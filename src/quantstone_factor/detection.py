"""Factor diagnostics: forward Rank IC and periodic buy-and-hold portfolios."""
from collections import defaultdict
from datetime import date
import math
import statistics
from .return_labels import LABELS, entry_offset, open_portfolios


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


def stratification(rows, groups):
    """Compare group returns on common, complete formation-date cross sections."""
    def summary(items):
        complete = [r['values'] for r in items if all(v is not None for v in r['values'])]
        if not complete:
            return dict(samples=0, excluded=len(items), monotonicity=None, adjacent_ratio=None,
                        spread=None, win_ratio=None)
        means = [statistics.fmean(r[i] for r in complete) for i in range(groups)]
        spreads = [r[-1]-r[0] for r in complete]
        return dict(samples=len(complete), excluded=len(items)-len(complete),
                    monotonicity=_correlation(list(range(groups)), means),
                    adjacent_ratio=sum(b>a for a,b in zip(means,means[1:]))/(groups-1),
                    spread=statistics.fmean(spreads), win_ratio=sum(v>0 for v in spreads)/len(spreads))
    years = sorted({r['date'][:4] for r in rows})
    return dict(**summary(rows), convention='raw_high_minus_low_complete_sections',
                yearly=[dict(year=y, **summary([r for r in rows if r['date'].startswith(y)])) for y in years])


def calculate(factors, calendar, prices, *, horizon=20, groups=10, progress=None, return_label='close_close', entry_prices=None, exit_prices=None, suspensions=frozenset(), delistings=None, buy_blocks=None, sell_blocks=None, schedule=None, native_prepared=None):
    """Calculate diagnostics from factor tuples and adjusted-close price mapping.

    factors: iterable of (day, symbol, value), with at most one selected observation
    timestamp per symbol/day. prices: (symbol, day) -> positive adjusted close.
    """
    if schedule is not None:
        from .models import TradingSchedule
        schedule = TradingSchedule.model_validate(schedule)
        horizon = schedule.entry_day + schedule.holding_days
    if return_label not in LABELS:
        raise ValueError('未知收益口径')
    entry_prices = prices if entry_prices is None else entry_prices
    exit_prices = prices if exit_prices is None else exit_prices
    if horizon < 1:
        raise ValueError('收益周期必须为正整数')
    if groups < 2 or groups > 20:
        raise ValueError('分组数必须在2到20之间')
    calendar = sorted(set(map(_day, calendar)))
    location = {day:index for index,day in enumerate(calendar)}
    sections = defaultdict(list)
    for day, symbol, value in factors:
        if value is not None and math.isfinite(float(value)):
            sections[_day(day)].append((str(symbol), float(value)))

    delistings = delistings or {}
    buy_blocks, sell_blocks = buy_blocks or {}, sell_blocks or {}
    if schedule is not None and sections and all(d in location for d in sections):
        from . import native_engine
        engine_binary = native_engine.executable()
        if engine_binary:
            return native_engine.calculate_engine(engine_binary, sections, calendar, prices, entry_prices,
                exit_prices, groups, schedule, progress or (lambda *args: None), suspensions, delistings,
                buy_blocks, sell_blocks, return_label, prepared_path=native_prepared)
    if native_prepared is not None:
        raise RuntimeError('已准备原生行情，但 Rust 检测引擎不可用')
    trade_events = []
    delisted_labels = set()
    suspended_labels = set()
    missing_warnings = {}

    def label_return(symbol, signal_day, end_day):
        start_day = calendar[location[signal_day]+(schedule.entry_day if schedule else entry_offset(return_label))]
        first, last = entry_prices.get((symbol,start_day)), exit_prices.get((symbol,end_day))
        if symbol in delistings and end_day >= delistings[symbol]:
            delisted_labels.add((symbol,signal_day))
            return None
        if (symbol,end_day) in suspensions:
            suspended_labels.add((symbol,signal_day))
            return None
        for day,price in [(start_day,first),(end_day,last)]:
            if price is None and (symbol,day) not in suspensions:
                missing_warnings[(symbol,str(day))] = dict(symbol=symbol,date=str(day),reason='收益标签价格缺失且无当日停牌或已退市依据，暂按停牌处理，标签保留缺失')
        return last/first-1 if first is not None and last is not None and first>0 and last>0 else None

    progress = progress or (lambda *args: None)
    from .native_statistics import executable, calculate_statistics
    binary = executable()
    stats = (calculate_statistics(binary, sections, calendar, location, horizon, groups, label_return, progress)
             if binary else statistics_python(sections, calendar, location, horizon, groups, label_return, progress))
    layering = stats['stratification']
    mean, std, direction = stats['mean_ic'], stats['ic_std'], stats['direction']
    ic, cumulative = stats['ic'], stats['cumulative_ic']
    excluded_horizon, excluded_prices = stats['excluded_horizon'], stats['excluded_prices']
    values = [r['value'] for r in ic]

    if schedule is not None or return_label != 'close_close':
        result = dict(stratification=layering,horizon=horizon, groups=groups, direction=direction,
            methodology_version=4, group_return_horizon=horizon,
            mean_ic=mean, ic_std=std, icir=mean/std if std else None,
            positive_ratio=sum(v>0 for v in values)/len(values), observations=len(ic),
            excluded_horizon=excluded_horizon, excluded_prices=excluded_prices,
            ic=ic, cumulative_ic=cumulative,
            group_mean_returns=stats['group_mean_returns'],
            group_mean_observations=stats['group_mean_observations'],
            return_label=return_label, label=LABELS[return_label], label_version=1)
        if schedule is not None:
            from .scheduled_portfolios import scheduled_portfolios
            result.update(scheduled_portfolios(sections,calendar,prices,entry_prices,exit_prices,groups,schedule,progress,suspensions,delistings,buy_blocks,sell_blocks))
        else:
            result.update(open_portfolios(sections,calendar,prices,entry_prices,exit_prices,horizon,groups,return_label,progress,suspensions,delistings,buy_blocks,sell_blocks))
        result["delisting_missing_labels"] = len(delisted_labels)
        result["suspension_missing_labels"] = len(suspended_labels)
        for warning in result.get('missing_market_warnings',[]):
            missing_warnings[(warning['symbol'],warning['date'])] = warning
        result['missing_market_warnings'] = list(missing_warnings.values())
        result['missing_market_policy'] = 'assume_suspended_and_warn'
        return result

    # Equal capital at formation, fixed adjusted-share quantities until the
    # next scheduled rebalance. Daily weights drift with prices.
    section_positions = sorted(location[d] for d in sections if d in location)
    first = section_positions[0]
    last_formation = first + ((section_positions[-1]-first)//horizon)*horizon
    end = min(last_formation+horizon, len(calendar)-1)
    net_values = [1.0]*groups
    holdings = [[] for _ in range(groups)]
    cash = list(net_values)
    curves = [dict(date=str(calendar[first]), values=list(net_values))]
    group_returns, rebalances, turnovers = [], [], []
    stale_marks = missing_entries = 0
    writeoffs = []
    for position in range(first, end+1):
        if position == first or (position-first) % 20 == 0 or position == end:
            progress("计算分组组合", position-first+1, end-first+1)
        day = calendar[position]
        previous = list(net_values)
        if position > first:
            for i, portfolio in enumerate(holdings):
                for holding in portfolio:
                    price = prices.get((holding[0], day))
                    if holding[0] in delistings and day >= delistings[holding[0]]:
                        if holding[1] > 0:
                            writeoffs.append(dict(date=str(day),symbol=holding[0],group=i+1,loss_nav=holding[1]*holding[2]))
                        holding[1] = holding[2] = 0.
                    elif price is not None and math.isfinite(price) and price > 0:
                        holding[2] = price
                    else:
                        stale_marks += 1
                        if (holding[0],day) not in suspensions:
                            missing_warnings[(holding[0],str(day))] = dict(symbol=holding[0],date=str(day),reason='持仓行情缺失且无当日停牌或已退市依据，暂按停牌保留持仓及最近有效估值')
                net_values[i] = cash[i] + sum(qty*price for _, qty, price in portfolio)
            curves.append(dict(date=str(day), values=list(net_values)))
            group_returns.append(dict(date=str(day), returns=[v/p-1 if p else None for v,p in zip(net_values, previous)]))
        if position < end and (position-first)%horizon == 0 and day in sections:
            ordered = sorted(sections[day], key=lambda row: (row[1], row[0]))
            buckets = [[] for _ in range(groups)]
            slots = [0]*groups
            for index, (symbol, _) in enumerate(ordered):
                group = min(groups-1,index*groups//len(ordered))
                slots[group] += 1
                price = prices.get((symbol, day))
                if (symbol,day) in buy_blocks:
                    trade_events.append(dict(date=str(day),symbol=symbol,group=group+1,side="buy",reason=buy_blocks[(symbol,day)]))
                elif price is not None and math.isfinite(price) and price > 0 and (symbol,day) not in suspensions and not (symbol in delistings and day >= delistings[symbol]):
                    buckets[min(groups-1, index*groups//len(ordered))].append((symbol, price))
                else:
                    missing_entries += 1
            turnover_values = []
            for i, bucket in enumerate(buckets):
                equity = net_values[i]
                before = {symbol: qty*price/equity for symbol,qty,price in holdings[i]} if equity else {}
                locked = [h for h in holdings[i] if h[1]>0 and ((h[0],day) in suspensions or (h[0],day) in sell_blocks or prices.get((h[0],day)) is None)]
                for h in locked:
                    if (h[0],day) in sell_blocks:
                        trade_events.append(dict(date=str(day),symbol=h[0],group=i+1,side="sell",reason=sell_blocks[(h[0],day)]))
                locked_symbols = {h[0] for h in locked}
                bucket = [(s,p) for s,p in bucket if s not in locked_symbols]
                budget = max(0.,equity-sum(q*p for _,q,p in locked))
                after = {s:q*p/equity for s,q,p in locked} if equity else {}
                after.update({s:budget/slots[i]/equity for s,_ in bucket} if equity and bucket else {})
                old_cash = cash[i]/equity if equity else 1.0
                remaining = max(0.,budget-budget*len(bucket)/slots[i]) if slots[i] else budget
                new_cash = remaining/equity if equity else 1.0
                # One-way reallocated capital, including cash as an asset.
                turnover_values.append((sum(abs(after.get(symbol,0)-before.get(symbol,0))
                                            for symbol in before.keys() | after.keys())
                                        + abs(new_cash-old_cash))/2)
                holdings[i] = locked + [[symbol, budget/slots[i]/price, price] for symbol, price in bucket]
                cash[i] = remaining
            turnovers.append(dict(date=str(day), initial=not rebalances, values=turnover_values))
            rebalances.append(str(day))
    periods = len(group_returns)
    annualized = [value**(252/periods)-1 if periods and value >= 0 else None for value in net_values]
    regular_turnover = [row['values'] for row in turnovers if not row['initial']]
    result = dict(
        stratification=layering,
        turnover_convention='half_l1_including_cash_excluding_initial',
        group_turnover=turnovers,
        group_turnover_mean=[statistics.fmean(row[i] for row in regular_turnover) if regular_turnover else None for i in range(groups)],
        group_turnover_annualized=[sum(row[i] for row in regular_turnover)*252/periods if regular_turnover and periods else None for i in range(groups)],
        horizon=horizon, groups=groups, direction=direction,
        methodology_version=2, group_return_horizon=horizon, rebalance_dates=rebalances,
        valuation_missing_samples=stale_marks, entry_missing_samples=missing_entries,
        group_mean_returns=stats['group_mean_returns'],
        group_mean_observations=stats['group_mean_observations'],
        mean_ic=mean, ic_std=std, icir=mean/std if std else None,
        positive_ratio=sum(value > 0 for value in values)/len(values),
        observations=len(ic), excluded_horizon=excluded_horizon,
        excluded_prices=excluded_prices, ic=ic, cumulative_ic=cumulative,
        group_returns=group_returns, group_curves=curves,
        group_annualized=annualized,
    )

    result.update(trade_constraint_events=trade_events,trading_constraint_policy="price_limits_cash_reserved_v1",missing_market_warnings=list(missing_warnings.values()),missing_market_policy='assume_suspended_and_warn',delisting_policy='write_off_at_delisting',delisting_writeoffs=writeoffs,
                  delisting_missing_labels=len(delisted_labels),return_label=return_label, label=LABELS[return_label], label_version=1)
    return result


def statistics_python(sections, calendar, location, horizon, groups, label_return, progress):
    ic, period_means = [], [[] for _ in range(groups)]
    excluded_horizon = excluded_prices = 0
    group_period_rows = []
    for count, day in enumerate(sorted(sections), 1):
        if count == 1 or count % 20 == 0 or count == len(sections):
            progress("计算 Rank IC", count, len(sections))
        position = location.get(day)
        if position is None or position + 1 >= len(calendar):
            continue
        horizon_day = calendar[position+horizon] if position+horizon < len(calendar) else None
        pairs = []
        if horizon_day:
            for symbol, value in sections[day]:
                future = label_return(symbol, day, horizon_day)
                if future is None:
                    excluded_prices += 1
                else:
                    pairs.append((symbol, value, future))
            value = _correlation([r[1] for r in pairs], [r[2] for r in pairs])
            if value is not None:
                ic.append(dict(date=str(day), value=value, samples=len(pairs)))
        else:
            excluded_horizon += len(sections[day])

        # Rank before checking future availability: missing labels must not
        # change which quantile a security belongs to.
        ordered = sorted(sections[day], key=lambda row: (row[1], row[0]))
        buckets = [[] for _ in range(groups)]
        if horizon_day:
            for index, (symbol, _) in enumerate(ordered):
                future = label_return(symbol, day, horizon_day)
                if future is not None:
                    buckets[min(groups-1, index*groups//len(ordered))].append(future)
            group_period_rows.append(dict(date=str(day),values=[statistics.fmean(b) if b else None for b in buckets]))
            for i, bucket in enumerate(buckets):
                if bucket:
                    period_means[i].append(statistics.fmean(bucket))

    layering = stratification(group_period_rows, groups)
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

    return dict(stratification=layering, mean_ic=mean, ic_std=std,
        icir=mean/std if std else None, direction=direction,
        positive_ratio=sum(v>0 for v in values)/len(values), observations=len(ic),
        excluded_horizon=excluded_horizon, excluded_prices=excluded_prices,
        ic=ic, cumulative_ic=cumulative,
        group_mean_returns=[statistics.fmean(v) if v else None for v in period_means],
        group_mean_observations=[len(v) for v in period_means])
