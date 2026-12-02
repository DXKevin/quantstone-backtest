"""Versioned return labels, independent of factor computation and report UI."""
from datetime import datetime, time
from zoneinfo import ZoneInfo
import math

LABELS = {
    'close_close': '当日收盘 → 第N日收盘',
    'next_open_close': '次日开盘 → 第N日收盘',
    'open_vwap': '当日开盘 → 第N日全天均价',
}


def entry_offset(label):
    return 1 if label == 'next_open_close' else 0


def eligible(available_at, entry_day, label):
    # Close-to-close is a conventional statistical label, not executable P&L.
    if label == 'close_close':
        return True
    stamp = datetime.fromisoformat(available_at)
    if stamp.utcoffset() is None:
        raise ValueError('因子可用时间必须包含时区')
    return stamp <= datetime.combine(entry_day, time(9, 30), ZoneInfo('Asia/Shanghai'))


def price_maps(daily, adjustments):
    factors = {(r['ts_code'], r['trade_date']):r['adj_factor'] for r in adjustments}
    maps = {key:{} for key in ('close','open','vwap')}
    for row in daily:
        key = row['ts_code'], row['trade_date']
        adj = factors.get(key)
        if adj is None or not math.isfinite(float(adj)) or float(adj) <= 0:
            continue
        volume, amount = row.get('vol'), row.get('amount')
        vwap = float(amount)*10/float(volume) if amount is not None and volume is not None and float(volume)>0 else None
        for field, value in [('close',row.get('close')),('open',row.get('open')),('vwap',vwap)]:
            if value is not None:
                adjusted = float(value)*float(adj)
                if math.isfinite(adjusted) and adjusted>0:
                    maps[field][key] = adjusted
    return maps


def trading_constraints(daily, limits, label):
    """Compare raw prices with raw limits; never use future highs for open buys."""
    from decimal import Decimal
    lookup = {(r['ts_code'], r['trade_date']): r for r in limits}
    buy, sell = {}, {}
    for row in daily:
        key = row['ts_code'], row['trade_date']
        limit = lookup.get(key, {})
        def at(field, bound, upper):
            value, threshold = row.get(field), limit.get(bound)
            if value is None or threshold is None:
                return False
            value, threshold = Decimal(str(value)), Decimal(str(threshold))
            return value.is_finite() and threshold.is_finite() and threshold > 0 and (value >= threshold if upper else value <= threshold)
        if at('close' if label == 'close_close' else 'open', 'up_limit', True):
            buy[key] = '买入时点涨停，跳过买入并保留现金'
        if at('high' if label == 'open_vwap' else 'close', 'down_limit', False):
            sell[key] = '全天跌停，延期卖出' if label == 'open_vwap' else '收盘跌停，延期卖出'
    return buy, sell


def open_portfolios(sections, calendar, prices, entries, exits, horizon, groups, label, progress, suspensions=frozenset(), delistings=None, buy_blocks=None, sell_blocks=None):
    """Non-overlapping, fixed-share cohorts. Never recycle exit-day VWAP at open."""
    import statistics
    delistings = delistings or {}
    buy_blocks, sell_blocks = buy_blocks or {}, sell_blocks or {}
    trade_events = []
    writeoffs = []
    missing_warnings = {}
    positions = {day:i for i,day in enumerate(calendar)}
    first = min(positions[d] for d in sections if d in positions)
    last = max(positions[d] for d in sections if d in positions)
    offset = entry_offset(label)
    stride = horizon+1 if label == 'open_vwap' else horizon
    formations = [i for i in range(first,last+1,stride) if calendar[i] in sections and i+horizon<len(calendar)]
    if not formations:
        raise ValueError('没有完整的分组持有周期')
    start, end = formations[0]+offset, formations[-1]+horizon
    equity = [1.0]*groups
    cash = list(equity)
    holdings = [[] for _ in range(groups)]
    curves, returns, turnovers, rebalances = [], [], [], []
    missing = stale = delayed = 0
    entry_schedule = {i+offset:i for i in formations}
    exit_schedule = {i+horizon for i in formations}
    for position in range(start,end+1):
        day = calendar[position]
        previous = list(equity)
        if (position-start)%20==0 or position==end:
            progress('计算分组组合',position-start+1,end-start+1)
        if position in entry_schedule:
            signal_day = calendar[entry_schedule[position]]
            ordered = sorted(sections[signal_day],key=lambda r:(r[1],r[0]))
            buckets = [[] for _ in range(groups)]
            slots = [0]*groups
            for index,(symbol,_) in enumerate(ordered):
                group = min(groups-1,index*groups//len(ordered))
                slots[group] += 1
                price = entries.get((symbol,day))
                if price is None or (symbol,day) in suspensions or (symbol in delistings and day >= delistings[symbol]):
                    missing += 1
                    if price is None and (symbol,day) not in suspensions and not (symbol in delistings and day>=delistings[symbol]):
                        missing_warnings[(symbol,day)] = dict(symbol=symbol,date=str(day),reason='缺少买入价格且无当日停牌或已退市依据，暂按停牌跳过买入')
                elif (symbol,day) in buy_blocks:
                    trade_events.append(dict(date=str(day),symbol=symbol,group=group+1,side="buy",reason=buy_blocks[(symbol,day)]))
                else:
                    buckets[group].append((symbol,price))
            amounts=[]
            for i,bucket in enumerate(buckets):
                # Suspended positions remain funded; only settled cash can be invested.
                locked = {h[0] for h in holdings[i]}
                bucket = [(s,p) for s,p in bucket if s not in locked]
                budget = cash[i]
                holdings[i].extend([s,budget/slots[i]/p,p,entry_schedule[position]+horizon]
                                   for s,p in bucket if budget>0)
                invested = budget*len(bucket)/slots[i] if slots[i] else 0.
                cash[i] = max(0.,budget-invested)
                amounts.append(invested/equity[i] if equity[i]>0 else 0.)
            turnovers.append(dict(date=str(day),initial=not rebalances,values=amounts))
            rebalances.append(str(day))
        sold=[]
        for i,portfolio in enumerate(holdings):
            retained=[]
            proceeds=0.
            for holding in portfolio:
                symbol,quantity,mark,due = holding
                exiting = position >= due
                suspended = (symbol,day) in suspensions
                price = (exits if exiting else prices).get((symbol,day))
                if symbol in delistings and day >= delistings[symbol]:
                    writeoffs.append(dict(date=str(day),symbol=symbol,group=i+1,loss_nav=quantity*mark))
                elif suspended:
                    stale += 1
                    if position == due:
                        delayed += 1
                    retained.append(holding)
                elif price is None:
                    kind = '指定退出价格' if exiting else '持仓估值价格'
                    missing_warnings[(symbol,day)] = dict(symbol=symbol,date=str(day),reason=f'缺少{kind}且无当日停牌或已退市依据，暂按停牌保留持仓及最近有效估值')
                    stale += 1
                    if position == due:
                        delayed += 1
                    retained.append(holding)
                elif exiting and (symbol,day) in sell_blocks:
                    trade_events.append(dict(date=str(day),symbol=symbol,group=i+1,side="sell",reason=sell_blocks[(symbol,day)]))
                    holding[2] = prices.get((symbol,day),mark)
                    retained.append(holding)
                elif exiting:
                    proceeds += quantity*price
                else:
                    holding[2] = price
                    retained.append(holding)
            cash[i] += proceeds
            holdings[i] = retained
            equity[i]=cash[i]+sum(h[1]*h[2] for h in retained)
            sold.append(proceeds/equity[i] if equity[i]>0 else 0.)
        if position in exit_schedule or any(sold):
            turnovers.append(dict(date=str(day),initial=False,values=sold))
        curves.append(dict(date=str(day),values=list(equity)))
        returns.append(dict(date=str(day),returns=[v/p-1 if p else None for v,p in zip(equity,previous)]))
    periods=len(returns)
    regular=[t['values'] for t in turnovers if not t['initial']]
    return dict(trade_constraint_events=trade_events,trading_constraint_policy="price_limits_cash_reserved_v1",group_curves=curves,group_returns=returns,rebalance_dates=rebalances,
        portfolio_schedule='non_overlapping_fixed_shares',rebalance_interval=stride,
        group_annualized=[v**(252/periods)-1 if v>=0 else None for v in equity],
        valuation_missing_samples=stale,entry_missing_samples=missing,
        suspension_delayed_exits=delayed,unliquidated_positions=sum(map(len,holdings)),
        suspension_policy="hold_until_tradable_with_locked_capital",
        delisting_policy="write_off_at_delisting",delisting_writeoffs=writeoffs,
        missing_market_warnings=list(missing_warnings.values()),
        turnover_convention='cash_entry_exit_half_l1_excluding_initial',group_turnover=turnovers,
        group_turnover_mean=[statistics.fmean(t[i] for t in regular) if regular else None for i in range(groups)],
        group_turnover_annualized=[sum(t[i] for t in regular)*252/periods if regular else None for i in range(groups)])
