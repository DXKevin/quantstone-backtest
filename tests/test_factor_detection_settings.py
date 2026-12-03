"""Detection scope filters stored values; portfolio options leave statistics intact."""
from datetime import date,timedelta
import sqlite3
import sys
import types
import pytest
from quantstone_factor.api import calculate_detection
from quantstone_factor.models import DetectionScope, DetectionInput, FactorInput, TradingSchedule
from quantstone_factor.storage import write,read


@pytest.fixture
def market(monkeypatch,tmp_path):
    days=[date(2026,1,5)+timedelta(days=i) for i in range(3)]
    symbols=['000001.SZ','000002.SZ','600000.SH']
    class Table:
        def __init__(self,rows):self.rows=rows
        def to_pylist(self):return self.rows
    class Client:
        def __init__(self,*a):pass
        def coverage(self,*a):return {'last_partition':str(days[-1])}
        def read(self,dataset,**kw):
            if dataset.endswith('trade_cal'):return Table([dict(cal_date=d,is_open=True) for d in days])
            if dataset.endswith('daily'):
                return Table([dict(ts_code=s,trade_date=d,open=100.,close=100.+(i+1)*j,high=103.,vol=100.,amount=1000.+10*(i+1)*j) for i,s in enumerate(symbols) for j,d in enumerate(days)])
            if dataset.endswith('adj_factor'):return Table([dict(ts_code=s,trade_date=d,adj_factor=1.) for s in symbols for d in days])
            if dataset.endswith('stk_limit'):return Table([dict(ts_code=s,trade_date=d,up_limit=100.,down_limit=90.) for s in symbols for d in days])
            if dataset.endswith('stock_basic'):return Table([dict(ts_code=s,name=s) for s in symbols])
            if dataset.endswith('suspend_d'):return Table([])
            raise AssertionError(dataset)
    sdk=types.ModuleType('quantstone_sdk')
    sdk.QuantStoneClient=Client
    monkeypatch.setitem(sys.modules,'quantstone_sdk',sdk)
    with sqlite3.connect(tmp_path/'results.sqlite') as db:
        db.execute('CREATE TABLE values_table(day TEXT,symbol TEXT,value REAL,available_at TEXT,as_of TEXT)')
        for i,s in enumerate(symbols):
            # Values deliberately are not recomputed/ranked when selecting a subset.
            db.execute('INSERT INTO values_table VALUES(?,?,?,?,?)',(str(days[0]),s,10*(i+1),str(days[0])+'T09:25:00+08:00',str(days[0])+'T09:24:00+08:00'))
    write(tmp_path/'config.json',dict(universe=dict(exclude_st=True,exclude_bj=True)))
    return tmp_path


def test_all_samples_default_and_limits_do_not_change_ic(market):
    opts=dict(horizon=1,groups=2,schedule=TradingSchedule())
    constrained=calculate_detection(market,**opts)
    unconstrained=calculate_detection(market,**opts,price_limits=False)
    assert constrained['scope']=={'mode':'all','symbols':[]}
    assert constrained['calculation_universe']==dict(exclude_st=True,exclude_bj=True)
    for key in ('ic','group_mean_returns','stratification'):
        assert constrained[key]==unconstrained[key]
    assert constrained['group_curves'][-1]['values']==[1.,1.]
    assert unconstrained['group_curves'][-1]['values']!=[1.,1.]
    assert unconstrained['trade_constraint_events']==[]


def test_scope_is_intersection_and_never_recalculates_values(market):
    before=(market/'results.sqlite').read_bytes()
    result=calculate_detection(market,1,2,schedule=TradingSchedule(),scope={'mode':'symbols','symbols':['000001.SZ','600000.SH','999999.SH']})
    assert result['excluded_scope']==1
    assert result['scope_unavailable_symbols']==['999999.SH']
    assert result['ic'][0]['samples']==2
    assert (market/'results.sqlite').read_bytes()==before
    with pytest.raises(Exception,match='所选检测范围没有已计算'):
        calculate_detection(market,1,2,scope={'mode':'symbols','symbols':['999999.SH']})


def test_scope_validation():
    scope=DetectionScope(mode='symbols',symbols=[' 000001.sz','000001.SZ'])
    assert scope.symbols==['000001.SZ']
    for payload in ({'mode':'symbols','symbols':[]},{'symbols':['000001.SZ']},{'mode':'symbols','symbols':['000001']}):
        with pytest.raises(ValueError):DetectionScope(**payload)


def test_record_keeps_calculation_universe_and_detection_options(tmp_path):
    from quantstone_factor.research import Research
    manager=Research(tmp_path)
    try:
        f=manager.save(FactorInput(name='scope fixture',code='def compute(c): pass'))
        path=manager.runs/'0123456789abcdef0123456789abcdef';path.mkdir()
        write(path/'run.json',dict(id=path.name,factor_id=f['id'],status='completed'))
        write(path/'config.json',dict(universe=dict(exclude_st=True,exclude_bj=False)))
        config=DetectionInput(scope=DetectionScope(mode='symbols',symbols=['000001.SZ']),price_limits=False,schedule=TradingSchedule(signal_every=2))
        record=manager.begin_detection(path.name,config)
        write(path/'config.json',dict(universe={}))
        snapshot=read(manager.detections/record['id']/'detection.json')
        assert snapshot['calculation_universe']==dict(exclude_st=True,exclude_bj=False)
        assert snapshot['scope']==config.scope.model_dump()
        assert snapshot['price_limits'] is False
        assert snapshot['schedule']['signal_every']==2
    finally:manager.close()
