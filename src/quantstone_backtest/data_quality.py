"""Fail closed on unexplained market-data gaps; suspension evidence is explicit."""
import re
from collections import defaultdict
from datetime import datetime, time, timedelta

from .data import as_date

BASIC = 'tushare.cn.stock.stock_basic'
SUSPEND = 'tushare.cn.stock.suspend_d'


class MarketStatus:
    def __init__(self, client, start, end, warn):
        self.client, self.start, self.end, self.warn = client, start, end, warn
        self.basic = None
        self.suspensions = {}
        self.suspensions_loaded = False
        self.checked = set()
        self.halts = {}
        self.warned_holdings = set()
        self.bar_days = {}

    def info(self, symbol):
        if self.basic is None:
            self.basic = {r['ts_code']: r for r in self.client.read(BASIC).to_pylist()}
        row = self.basic.get(symbol)
        if not row or not row.get('list_date'):
            raise ValueError(f'{symbol} 缺少上市状态，无法核验交易资格')
        return row

    def suspension(self, symbol, day):
        if symbol not in self.suspensions:
            if not self.suspensions_loaded:
                rows = self.client.read(SUSPEND, start=self.start, end=self.end).to_pylist()
                for row in rows:
                    self.suspensions.setdefault(row["ts_code"], []).append(row)
                self.suspensions_loaded = True
            self.suspensions.setdefault(symbol, [])
        rows = [r for r in self.suspensions[symbol] if as_date(r['trade_date']) == day]
        stops = [r for r in rows if r.get('suspend_type') == 'S']
        # A same-day resume plus unspecified stop time is ambiguous, not a full-day halt.
        full = bool(stops) and all(not r.get('suspend_timing') for r in stops) and not any(r.get('suspend_type') == 'R' for r in rows)
        intervals = []
        for row in stops:
            value = str(row.get('suspend_timing') or '').strip()
            if not value:
                continue
            pieces = re.split(r'[,;，；]+', value)
            for piece in pieces:
                match = re.fullmatch(r'\s*(\d{2}:\d{2}(?::\d{2})?)\s*-\s*(\d{2}:\d{2}(?::\d{2})?)\s*',piece)
                if not match:
                    raise ValueError(f'{symbol} {day} 停牌时段格式无法确认：{value}')
                a,b = map(time.fromisoformat, match.groups())
                if a >= b:
                    raise ValueError(f'{symbol} {day} 停牌时段非法：{value}')
                intervals.append((a,b))
        return full, intervals

    def validate(self, symbol, day, bars, frequency, held=False):
        info = self.info(symbol)
        label = f"{symbol} {day}"
        if day < as_date(info['list_date']) or (info.get('delist_date') and day >= as_date(info['delist_date'])):
            if held:
                raise ValueError(f'{label} 已不处于上市交易期间，已有持仓缺少明确退出/估值规则')
            return 'inactive'
        key = symbol, day
        if key in self.checked:
            self.warn_holding(symbol, day, held)
            return
        if symbol not in self.bar_days:
            indexed = defaultdict(list)
            for bar in bars:
                indexed[(bar.start.date(), bar.frequency)].append(bar)
            self.bar_days[symbol] = indexed
        daily = self.bar_days[symbol].get((day, '1d'), [])
        minute = self.bar_days[symbol].get((day, '1m'), [])
        full, intervals = self.suspension(symbol, day)
        if not daily:
            if not full:
                raise ValueError(f'{label} 缺少当日日线，且无明确全天停牌依据（不能认定停牌）')
            if minute:
                raise ValueError(f'{label} 全天停牌记录与分钟行情冲突')
            self.halts[key] = '全天停牌'
        elif full:
            raise ValueError(f'{label} 全天停牌记录与行情冲突')
        elif frequency == '1m':
            available = {b.start.time() for b in minute}
            missing = []
            for i in range(240):
                stamp = datetime.combine(day,time(9,30))+timedelta(minutes=i if i<120 else i+90)
                end = stamp+timedelta(minutes=1)
                if stamp.time() not in available and not any(a<=stamp.time() and end.time()<=b for a,b in intervals):
                    missing.append(stamp.strftime('%H:%M'))
            if missing:
                raise ValueError(f'{label} 缺少分钟行情且无对应停牌依据：{", ".join(missing[:5])}（共{len(missing)}分钟）')
            if len(minute) != 240:
                self.halts[key] = '日内停牌'
        self.checked.add(key)
        self.warn_holding(symbol, day, held)

    def warn_holding(self, symbol, day, held):
        key = symbol, day
        if held and key in self.halts and key not in self.warned_holdings:
            self.warned_holdings.add(key)
            self.warn(f"持仓停牌：{symbol} {day} {self.halts[key]}，停牌期间沿用最近有效估值", day)

    def execution_unavailable_reason(self, symbol, timestamp):
        full, intervals = self.suspension(symbol, timestamp.date())
        if full or any(a <= timestamp.time() < b for a, b in intervals):
            return "已确认停牌，本次委托未成交，不顺延"
        return "本次执行缺少有效行情，委托不顺延"
