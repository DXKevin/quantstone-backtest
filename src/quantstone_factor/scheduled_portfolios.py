"""Cash-funded independent sleeves with explicit entry/exit ordering."""
import statistics


def scheduled_portfolios(sections, calendar, prices, entries, exits, groups, schedule,
                         progress, suspensions=frozenset(), delistings=None,
                         buy_blocks=None, sell_blocks=None):
    delistings, buy_blocks, sell_blocks = delistings or {}, buy_blocks or {}, sell_blocks or {}
    location = {d:i for i,d in enumerate(calendar)}
    first, last = min(location[d] for d in sections), max(location[d] for d in sections)
    formations = [(i, k % schedule.capital_batches) for k,i in enumerate(range(first,last+1,schedule.signal_every))
                  if calendar[i] in sections and i+schedule.entry_day+schedule.holding_days<len(calendar)]
    if not formations:
        raise ValueError('没有完整的分组持有周期')
    count = schedule.capital_batches
    # Each sleeve keeps its own P&L and unsettled holdings. No borrowing across sleeves.
    cash = [[1./count for _ in range(count)] for _ in range(groups)]
    holdings = [[[] for _ in range(count)] for _ in range(groups)]
    equity = [1.]*groups
    curves, returns, turnover, rebalances, events, writeoffs = [], [], [], [], [], []
    warnings = {}
    stale = missing = delayed = 0
    start = formations[0][0]+schedule.entry_day
    end = formations[-1][0]+schedule.entry_day+schedule.holding_days
    plans = {i+schedule.entry_day:(i,sleeve) for i,sleeve in formations}
    initialized = set()
    for position in range(start,end+1):
        day = calendar[position]
        previous = list(equity)
        if (position-start)%20==0 or position==end:
            progress('计算分批资金组合',position-start+1,end-start+1)

        def sell():
            nonlocal delayed
            amounts = [0.]*groups
            for g in range(groups):
                for b in range(count):
                    retained=[]
                    for h in holdings[g][b]:
                        symbol,qty,mark,due=h
                        if symbol in delistings and day>=delistings[symbol]:
                            writeoffs.append(dict(date=str(day),symbol=symbol,group=g+1,loss_nav=qty*mark))
                            continue
                        if position<due:
                            retained.append(h);continue
                        price=exits.get((symbol,day))
                        if (symbol,day) in suspensions or price is None or (symbol,day) in sell_blocks:
                            retained.append(h)
                            if position==due:delayed+=1
                            if (symbol,day) in sell_blocks:
                                events.append(dict(date=str(day),symbol=symbol,group=g+1,side='sell',reason=sell_blocks[(symbol,day)]))
                            elif price is None and (symbol,day) not in suspensions:
                                warnings[(symbol,day)]=dict(date=str(day),symbol=symbol,reason='指定退出行情缺失，保留持仓并锁定资金，待后续退出')
                        else:
                            cash[g][b]+=qty*price
                            amounts[g]+=qty*price
                    holdings[g][b]=retained
            if any(amounts):
                turnover.append(dict(date=str(day),initial=False,values=[a/p if p else 0. for a,p in zip(amounts,previous)]))

        def buy():
            nonlocal missing
            if position not in plans:return
            signal,b=plans[position]
            ordered=sorted(sections[calendar[signal]],key=lambda r:(r[1],r[0]))
            buckets=[[] for _ in range(groups)]
            for n,(symbol,_) in enumerate(ordered):
                buckets[min(groups-1,n*groups//len(ordered))].append(symbol)
            amounts=[0.]*groups
            for g,bucket in enumerate(buckets):
                budget=cash[g][b]
                allocation=budget/len(bucket) if bucket else 0.
                if allocation<=0:continue
                for symbol in bucket:
                    price=entries.get((symbol,day))
                    if symbol in delistings and day>=delistings[symbol]:continue
                    if price is None or (symbol,day) in suspensions:
                        missing+=1
                        if price is None and (symbol,day) not in suspensions:
                            warnings[(symbol,day)]=dict(date=str(day),symbol=symbol,reason='买入行情缺失，跳过并保留现金')
                        continue
                    if (symbol,day) in buy_blocks:
                        events.append(dict(date=str(day),symbol=symbol,group=g+1,side='buy',reason=buy_blocks[(symbol,day)]));continue
                    holdings[g][b].append([symbol,allocation/price,price,position+schedule.holding_days])
                    amounts[g]+=allocation
                cash[g][b]=max(0.,budget-amounts[g])
            turnover.append(dict(date=str(day),initial=b not in initialized,values=[a/p if p else 0. for a,p in zip(amounts,previous)]))
            initialized.add(b);rebalances.append(str(day))

        if schedule.exit_before_entry:sell();buy()
        else:buy();sell()  # Equal timestamps do not promise immediate reuse.
        for g in range(groups):
            for b in range(count):
                for h in holdings[g][b]:
                    mark=prices.get((h[0],day))
                    if mark is not None:h[2]=mark
                    else:
                        stale+=1
                        if (h[0],day) not in suspensions:
                            warnings[(h[0],day)]=dict(date=str(day),symbol=h[0],reason='持仓估值行情缺失，沿用最近有效估值')
            equity[g]=sum(cash[g])+sum(h[1]*h[2] for bucket in holdings[g] for h in bucket)
        curves.append(dict(date=str(day),values=list(equity)))
        returns.append(dict(date=str(day),returns=[v/p-1 if p else None for v,p in zip(equity,previous)]))
    periods=len(returns)
    regular=[t['values'] for t in turnover if not t['initial']]
    return dict(methodology_version=5, portfolio_schedule='scheduled_cash_sleeves',
        schedule=schedule.model_dump(),capital_batches=count,label=schedule.label,label_version=2,
        horizon=schedule.holding_days,group_return_horizon=schedule.holding_days,
        group_curves=curves,group_returns=returns,rebalance_dates=rebalances,rebalance_interval=schedule.signal_every,
        group_annualized=[v**(252/periods)-1 if v>=0 else None for v in equity],
        valuation_missing_samples=stale,entry_missing_samples=missing,suspension_delayed_exits=delayed,
        unliquidated_positions=sum(len(b) for g in holdings for b in g),
        delisting_policy='write_off_at_delisting',delisting_writeoffs=writeoffs,
        missing_market_warnings=list(warnings.values()),trade_constraint_events=events,
        trading_constraint_policy='price_limits_cash_reserved_v1',
        turnover_convention='cash_entry_exit_half_l1_excluding_each_sleeve_initial',group_turnover=turnover,
        group_turnover_mean=[statistics.fmean(t[g] for t in regular) if regular else None for g in range(groups)],
        group_turnover_annualized=[sum(t[g] for t in regular)*252/periods if regular else None for g in range(groups)])
