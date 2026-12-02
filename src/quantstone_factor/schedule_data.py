"""Execution price selection; fixed-minute trades use the next end-labelled bar's open."""
from datetime import datetime, timedelta
import math


def execution_prices(client, daily, adjustments, limits, schedule, start, end, symbols, progress):
    adj={(r['ts_code'],r['trade_date']):r['adj_factor'] for r in adjustments}
    daily_lookup={(r['ts_code'],r['trade_date']):r for r in daily if r['ts_code'] in symbols}
    limit_lookup={(r['ts_code'],r['trade_date']):r for r in limits}
    minute_maps={}
    for clock in {schedule.entry_time,schedule.exit_time}-{'09:30','15:00','vwap'}:
        stamp=datetime.strptime(clock,'%H:%M')+timedelta(minutes=1)
        bar_time=stamp.hour*10000+stamp.minute*100
        progress(f'读取 {clock} 分钟成交参考价')
        rows=client.read('tb_sbkj2077.cn.stock.minute_1m',start=start,end=end,bar_time=bar_time).to_pylist()
        minute_maps[clock]={(r['ts_code'],r['trade_date']):r.get('open') for r in rows if r['ts_code'] in symbols and int(r['bar_time'])==bar_time}
        if not minute_maps[clock]:
            raise ValueError(f'{clock} 没有可用分钟行情，不能使用日线替代指定时点成交')
    def raw(row,key,clock):
        if clock=='09:30':return row.get('open')
        if clock=='15:00':return row.get('close')
        if clock=='vwap':
            vol,amt=row.get('vol'),row.get('amount')
            return amt*10/vol if vol and amt is not None and vol>0 else None
        return minute_maps[clock].get(key)
    entries,exits,buy,sell={},{},{},{}
    for key,row in daily_lookup.items():
        entry,exit=raw(row,key,schedule.entry_time),raw(row,key,schedule.exit_time)
        factor=adj.get(key)
        for mapping,value in ((entries,entry),(exits,exit)):
            if value is not None and factor is not None and math.isfinite(float(value)) and math.isfinite(float(factor)) and value>0 and factor>0:
                mapping[key]=float(value)*float(factor)
        bounds=limit_lookup.get(key,{})
        upper,lower=bounds.get('up_limit'),bounds.get('down_limit')
        if entry is not None and upper is not None and upper>0 and entry>=upper-1e-8:
            buy[key]='买入时点涨停，跳过并保留现金'
        comparison=row.get('high') if schedule.exit_time=='vwap' else exit
        if comparison is not None and lower is not None and lower>0 and comparison<=lower+1e-8:
            sell[key]='退出时段跌停，保留持仓并延期卖出'
    return entries,exits,buy,sell
