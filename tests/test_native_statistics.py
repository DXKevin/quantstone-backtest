"""Both numerical statistics and complete reports must preserve existing semantics."""
from datetime import date, timedelta
import random

import pytest

from quantstone_factor.detection import calculate
from quantstone_factor import native_statistics
from test_native_factor_data import binary


def equivalent(actual, expected, path='root'):
    if isinstance(expected, dict):
        assert actual.keys() == expected.keys(), path
        for key in expected:
            equivalent(actual[key], expected[key], path+'.'+key)
    elif isinstance(expected, list):
        assert len(actual) == len(expected), path
        for i, (a, b) in enumerate(zip(actual, expected)):
            equivalent(a, b, f'{path}[{i}]')
    elif isinstance(expected, float):
        assert actual == pytest.approx(expected, rel=1e-12, abs=1e-12), path
    else:
        assert actual == expected, path


@pytest.mark.parametrize('groups', [2, 5, 10, 20])
@pytest.mark.parametrize('horizon,label', [(1,'close_close'), (3,'next_open_close'), (4,'open_vwap')])
@pytest.mark.parametrize('scheduled', [False, True])
def test_report_parity_with_ties_missing_labels_and_trading_rules(binary, monkeypatch, groups, horizon, label, scheduled):
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BACKEND','python')
    rng = random.Random(82)
    days = [date(2023,12,20)+timedelta(days=i) for i in range(30)]
    symbols = [f'{i:06}.SZ' for i in range(27)]
    prices = {(s,d):100+rng.random()*20 for s in symbols for d in days}
    # Several tied values, including constant cross sections and invalid factors.
    factors = [(d,s, rng.choice([0.,0.,0.,1.,-1.,rng.random()])) for d in days for s in symbols]
    factors += [(days[0], 'NULL', None), (days[1], 'NAN', float('nan'))]
    if not scheduled:
        factors += [(date(1999,1,1), symbols[0], 1.)]  # legacy out-of-calendar handling
    suspensions = {(symbols[2], days[3]), (symbols[2], days[4])}
    for key in suspensions | {(symbols[7],days[8]), (symbols[0],days[0])}:
        prices.pop(key)
    opts = dict(horizon=horizon, groups=groups, return_label=label,
                suspensions=suspensions, delistings={symbols[5]:days[16]},
                buy_blocks={(symbols[9],days[0]):'buy limit'},
                sell_blocks={(symbols[9],days[4]):'sell limit'})
    if scheduled:
        opts['schedule'] = dict(entry_day=0, entry_time='09:30', exit_time='vwap', holding_days=horizon,signal_every=horizon)
    monkeypatch.setenv('QUANTSTONE_FACTOR_STATS_BACKEND','python')
    expected = calculate(factors, days, prices, **opts)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY',binary)
    monkeypatch.setenv('QUANTSTONE_FACTOR_STATS_BACKEND','rust')
    progress = []
    actual = calculate(factors, days, prices, progress=lambda *args:progress.append(args), **opts)
    equivalent(actual, expected)
    assert any('Rust' in item[0] for item in progress)
    # Trading constraints affect portfolios, not the statistical sample.
    assert actual['ic'] == expected['ic']
    assert actual['missing_market_warnings'] == expected['missing_market_warnings']
    assert actual['group_curves'] == expected['group_curves']


@pytest.mark.parametrize('values', [[1.,1.,1.], [1.], []])
def test_degenerate_sections_raise_same_error(binary, monkeypatch, values):
    days = [date(2024,1,2), date(2024,1,3)]
    factors = [(days[0],str(i),v) for i,v in enumerate(values)]
    prices = {(str(i),d):float(10+i*(j+1)) for i in range(len(values)) for j,d in enumerate(days)}
    for mode in ['python','rust']:
        monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY',binary)
        monkeypatch.setenv('QUANTSTONE_FACTOR_STATS_BACKEND',mode)
        with pytest.raises(ValueError,match='没有可计算的未来1日 Rank IC'):
            calculate(factors,days,prices,horizon=1,groups=2)


def test_negative_direction_and_missing_labels_do_not_shift_groups(binary, monkeypatch):
    days=[date(2024,1,2),date(2024,1,3)]
    factors=[(days[0],str(i),float(i)) for i in range(6)]
    prices={(str(i),d):10. if j==0 else 20.-i for i in range(6) for j,d in enumerate(days)}
    prices.pop(('0',days[1]))
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY',binary)
    monkeypatch.setenv('QUANTSTONE_FACTOR_STATS_BACKEND','rust')
    result=calculate(factors,days,prices,horizon=1,groups=2)
    assert result['direction']==-1
    assert result['mean_ic']==-1.
    assert result['cumulative_ic'][0]['value']==1.
    assert result['group_mean_returns']==pytest.approx([.85,.6])
    assert result['excluded_prices']==1


def test_explicit_backend_and_old_binary(monkeypatch, tmp_path):
    old=tmp_path/'old';old.write_text('#!/bin/sh\nexit 1\n');old.chmod(0o755)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY',str(old))
    monkeypatch.setenv('QUANTSTONE_FACTOR_STATS_BACKEND','auto')
    assert native_statistics.executable() is None
    monkeypatch.setenv('QUANTSTONE_FACTOR_STATS_BACKEND','rust')
    with pytest.raises(RuntimeError,match='尚未安装'):
        native_statistics.executable()
    monkeypatch.setenv('QUANTSTONE_FACTOR_STATS_BACKEND','python')
    assert native_statistics.executable() is None


def test_selected_native_failure_does_not_fallback(tmp_path):
    failed=tmp_path/'failed';failed.write_text('#!/bin/sh\necho broken >&2\nexit 1\n');failed.chmod(0o755)
    with pytest.raises(RuntimeError,match='broken'):
        native_statistics.calculate_statistics(str(failed),{},[],{},1,2,lambda *a:None,lambda *a:None)
