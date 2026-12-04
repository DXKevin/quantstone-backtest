"""Parity of native preparation with the existing Python market-data conventions."""
from datetime import date
import os
from pathlib import Path
import subprocess

import pyarrow as pa
import pytest

from quantstone_factor import native_data
from quantstone_factor.models import TradingSchedule
from quantstone_factor.return_labels import price_maps
from quantstone_factor.schedule_data import execution_prices


@pytest.fixture(scope='module')
def binary(tmp_path_factory):
    configured = os.environ.get('QUANTSTONE_FACTOR_ENGINE_TEST_BINARY')
    if configured:
        return configured
    import shutil
    cargo = shutil.which('cargo')
    if not cargo:
        pytest.skip('Rust toolchain unavailable; native parity runs in Rust CI job')
    target = tmp_path_factory.mktemp('rust-target')
    manifest = Path(__file__).resolve().parents[1]/'native/factor-engine/Cargo.toml'
    subprocess.run([cargo, 'build', '--release', '--locked', '--manifest-path', str(manifest),
                    '--target-dir', str(target)], check=True)
    return str(target/'release/quantstone-factor-engine')


class NoMinuteClient:
    def read(self, *args, **kwargs):
        raise AssertionError('Daily price modes must not load minute data')


@pytest.mark.parametrize('entry,exit', [('09:30','vwap'), ('09:30','09:30'),
    ('15:00','15:00'), ('vwap','15:00'), ('15:00','09:30'), ('vwap','vwap')])
@pytest.mark.parametrize('use_limits', [True, False])
def test_native_matches_python(binary, entry, exit, use_limits):
    day = date(2024,1,2)
    daily, adjustment, limits = [], [], []
    for i in range(18):
        symbol = f'{i:06}.SZ'
        daily.append(dict(ts_code=symbol,trade_date=day,open=10.+i/10,close=9.+i/10,
                          high=10.+i/10,vol=100.+i,amount=110.+i))
        adjustment.append(dict(ts_code=symbol,trade_date=day,adj_factor=1.+i/10))
        limits.append(dict(ts_code=symbol,trade_date=day,up_limit=11.,down_limit=10.))
    daily[0]['open']=11.-5e-9  # Existing float tolerance at the limit.
    daily[1]['vol']=0.
    daily[2]['amount']=None
    daily[3]['close']=float('nan')
    daily[4]['open']=float('inf')
    daily[5]['close']=-1.
    daily[6]['high']=None
    adjustment[7]['adj_factor']=None
    adjustment[8]['adj_factor']=float('nan')
    adjustment[9]['adj_factor']=0.
    limits[10]['up_limit']=None
    limits[11]['down_limit']=None
    # Latest raw row invalidates execution price; close maps retain last valid value.
    daily.append(dict(daily[12],close=None,open=None))
    adjustment.append(dict(adjustment[13],adj_factor=2.))
    limits.append(dict(limits[14],up_limit=None))
    symbols={r['ts_code'] for r in daily if r['ts_code']!='000017.SZ'}
    if not use_limits: limits=[]
    schedule=TradingSchedule(entry_time=entry,exit_time=exit)
    actual=native_data.prepare(binary,pa.Table.from_pylist(daily),pa.Table.from_pylist(adjustment),
        pa.Table.from_pylist(limits),schedule,symbols,lambda *args:None)
    maps=price_maps(daily,adjustment)
    expected=execution_prices(NoMinuteClient(),daily,adjustment,limits,schedule,day,day,symbols,lambda *args:None)
    assert actual['close']==maps['close']
    for key,value in zip(('entries','exits','buys','sells'),expected):
        assert actual[key]==value
    assert actual['daily_keys']=={(r['ts_code'],r['trade_date']) for r in daily}
    assert actual['limit_keys']=={(r['ts_code'],r['trade_date']) for r in limits
                                if r['up_limit'] is not None and r['down_limit'] is not None}


def test_failures_are_not_silently_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY',str(tmp_path/'absent'))
    with pytest.raises(RuntimeError,match='不存在'):
        native_data.executable()


def test_legacy_minute_schedule_stays_python():
    schedule=TradingSchedule(entry_time='10:00',exit_time='15:00')
    assert not native_data.supported(schedule,pa.table({}))
    assert not native_data.supported(None,pa.table({}))


def test_buffer_conversion_handles_sliced_nullable_columns():
    col=pa.array([9.,None,3.],type=pa.float64()).slice(1)
    values=native_data._primitive_list(col)
    import math
    assert math.isnan(values[0]) and values[1]==3.
    assert native_data._primitive_list(pa.array([True,False,True]).slice(1))==[0,1]
    assert native_data._primitive_list(pa.array([3,4,5],type=pa.int32()).slice(1))==[4,5]
    assert native_data._primitive_list(pa.array([],type=pa.float64()))==[]


def test_python_backend_is_explicit(monkeypatch):
    monkeypatch.setenv('QUANTSTONE_FACTOR_DATA_BACKEND','python')
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY','/nonexistent')
    assert native_data.executable() is None


def test_engine_binary_override_and_legacy_alias(monkeypatch, tmp_path):
    monkeypatch.setenv('QUANTSTONE_FACTOR_DATA_BACKEND', 'auto')
    monkeypatch.delenv('QUANTSTONE_FACTOR_ENGINE_BINARY', raising=False)
    legacy = tmp_path/'old-engine'
    current = tmp_path/'new-engine'
    for path in (legacy, current):
        path.write_text('#!/bin/sh\nexit 0\n')
        path.chmod(0o755)
    monkeypatch.setenv('QUANTSTONE_FACTOR_DATA_BINARY', str(legacy))
    assert native_data.executable() == str(legacy)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY', str(current))
    assert native_data.executable() == str(current)
    monkeypatch.setenv('QUANTSTONE_FACTOR_ENGINE_BINARY', str(tmp_path/'missing'))
    with pytest.raises(RuntimeError, match='QUANTSTONE_FACTOR_ENGINE_BINARY'):
        native_data.executable()
