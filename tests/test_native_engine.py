"""Native scheduled portfolios preserve cash timing, labels and ordered audit events."""
from datetime import date, timedelta
import random

import pytest
from quantstone_factor.detection import calculate
from quantstone_factor import native_engine
from test_native_factor_data import binary
from test_native_statistics import equivalent


@pytest.mark.parametrize('entry,exit', [('09:30','vwap'),('15:00','09:30'),
    ('09:30','09:30'),('vwap','15:00'),('14:50','10:00')])
@pytest.mark.parametrize('entry_day,holding,every',[(0,1,1),(1,3,1),(0,5,2),(1,2,4)])
def test_cash_timing_and_audit_parity(binary,monkeypatch,entry,exit,entry_day,holding,every):
    rng=random.Random(17)
    days=[date(2023,12,20)+timedelta(days=i) for i in range(35)]
    symbols=[f'S{i:02}' for i in range(13)]
    factors=[(d,s,float(rng.randrange(-3,4))) for d in days for s in symbols if d not in (days[2],days[7],days[12])]
    closes={(s,d):float(10+rng.random()*3) for s in symbols for d in days}
    entries={k:v*.95 for k,v in closes.items()};exits={k:v*1.05 for k,v in closes.items()}
    suspensions={(symbols[0],d) for d in days[3:9]}
    for key in suspensions:
        closes.pop(key);entries.pop(key);exits.pop(key)
    # Unknown missing price, missing valuation only, entry-only and exit-only data.
    for d in days[15:]:
        exits.pop((symbols[3],d))
    for d in days[11:15]:
        closes.pop((symbols[2],d))
    entries.pop((symbols[8],days[4]))
    closes.pop((symbols[9],days[5]));entries.pop((symbols[9],days[5]))
    closes.pop((symbols[10],days[6]));exits.pop((symbols[10],days[6]))
    options=dict(groups=5,return_label='open_vwap',entry_prices=entries,exit_prices=exits,
        schedule=dict(entry_day=entry_day,entry_time=entry,exit_time=exit,holding_days=holding,signal_every=every),
        suspensions=suspensions,delistings={symbols[1]:days[18]},
        buy_blocks={(symbols[4],d):'买入涨停' for d in days[0:6]},
        sell_blocks={(symbols[5],d):'退出跌停' for d in days[5:]})
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY',binary)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BACKEND','python')
    monkeypatch.setenv('QUANTSTONE_FACTOR_STATS_BACKEND','python')
    expected=calculate(factors,days,closes,**options)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BACKEND','rust')
    actual=calculate(factors,days,closes,**options)
    equivalent(actual,expected)
    for field in ('trade_constraint_events','missing_market_warnings','entry_missing_samples',
                  'suspension_delayed_exits','unliquidated_positions','delisting_missing_labels',
                  'suspension_missing_labels','rebalance_dates'):
        assert actual[field]==expected[field]


def test_native_cash_sleeves_cannot_borrow(binary,monkeypatch):
    days=[date(2026,1,5)+timedelta(days=i) for i in range(4)]
    factors=[(d,s,i) for d in days[:3] for i,s in enumerate('AB')]
    prices={(s,d):100. for s in 'AB' for d in days}
    exits={k:110.+(k[0]=='B') for k in prices}
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY',binary)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BACKEND','rust')
    out=calculate(factors,days,prices,groups=2,schedule={},exit_prices=exits,
                  sell_blocks={('A',days[1]):'跌停'})
    assert out['capital_batches']==2
    assert out['group_curves'][-1]['values'][0]==pytest.approx(1.1)
    assert out['suspension_delayed_exits']==1
    assert out['group_turnover'][0]['initial'] is True


def test_old_binary_fallback_and_required_mode(monkeypatch,tmp_path):
    old=tmp_path/'old';old.write_text('#!/bin/sh\necho data_v1 statistics_v1\n');old.chmod(0o755)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY',str(old))
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BACKEND','auto')
    assert native_engine.executable() is None
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BACKEND','rust')
    with pytest.raises(RuntimeError,match='尚未安装'):native_engine.executable()


def test_no_ic_uses_same_validation_error(binary,monkeypatch):
    days=[date(2024,1,2),date(2024,1,3)]
    prices={(s,d):10. for s in 'AB' for d in days}
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY',binary)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BACKEND','rust')
    with pytest.raises(ValueError,match='没有可计算的未来1日 Rank IC'):
        calculate([(days[0],'A',1.),(days[0],'B',1.)],days,prices,groups=2,schedule={})


@pytest.mark.parametrize('entry,exit',[('09:30','vwap'),('15:00','09:30'),('vwap','15:00')])
@pytest.mark.parametrize('limits_enabled',[False,True])
def test_prepared_arrow_pipeline_matches_reference(binary,monkeypatch,tmp_path,entry,exit,limits_enabled):
    import pyarrow as pa
    from quantstone_factor import native_data
    from quantstone_factor.models import TradingSchedule
    days=[date(2024,1,2)+timedelta(days=i) for i in range(8)]
    symbols=[f'S{i}' for i in range(5)]
    daily=[];adj=[];limits=[]
    for j,d in enumerate(days):
        for i,s in enumerate(symbols):
            if i==2 and j==3:continue
            daily.append(dict(ts_code=s,trade_date=d,open=10.+i*.1+j*.2,close=10.+i*.1+j*(i+1)*.15,
                              high=11.,vol=100.,amount=100.+i+j*(i+1)))
            adj.append(dict(ts_code=s,trade_date=d,adj_factor=1. if j<4 else 1.1))
            limits.append(dict(ts_code=s,trade_date=d,up_limit=11.,down_limit=10.5))
    schedule=TradingSchedule(entry_time=entry,exit_time=exit,holding_days=2,signal_every=2)
    args=(binary,pa.Table.from_pylist(daily),pa.Table.from_pylist(adj),pa.Table.from_pylist(limits if limits_enabled else []),schedule,set(symbols),lambda *a:None)
    expected_data=native_data.prepare(*args)
    path=tmp_path/'market.arrow'
    native=native_data.prepare(*args,engine_path=path)
    assert path.is_file()
    assert not native['close'] and not native['entries'] and not native['exits']
    assert native['daily_keys']==expected_data['daily_keys']
    assert native['limit_keys']==expected_data['limit_keys']
    factors=[(d,s,float(i)) for d in days[:6] for i,s in enumerate(symbols)]
    opts=dict(groups=3,schedule=schedule,suspensions={(symbols[2],days[3])},delistings={symbols[4]:days[5]})
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY',binary)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BACKEND','python')
    monkeypatch.setenv('QUANTSTONE_FACTOR_STATS_BACKEND','python')
    expected=calculate(factors,days,expected_data['close'],entry_prices=expected_data['entries'],exit_prices=expected_data['exits'],
                       buy_blocks=expected_data['buys'],sell_blocks=expected_data['sells'],**opts)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BACKEND','rust')
    actual=calculate(factors,days,{},native_prepared=path,**opts)
    equivalent(actual,expected)


def test_prepared_data_cannot_silently_fallback(monkeypatch,tmp_path):
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BACKEND','python')
    days=[date(2024,1,2),date(2024,1,3)]
    with pytest.raises(RuntimeError,match='原生行情'):
        calculate([(days[0],'A',1.)],days,{},schedule={},native_prepared=tmp_path/'market.arrow')
