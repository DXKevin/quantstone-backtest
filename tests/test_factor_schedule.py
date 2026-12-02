from datetime import date,timedelta
import pytest
from quantstone_factor.models import TradingSchedule, DetectionInput, FactorInput
from quantstone_factor.scheduled_portfolios import scheduled_portfolios


def portfolio(schedule,blocked=None):
    days=[date(2026,1,5)+timedelta(days=i) for i in range(4)]
    sections={d:[('A',1),('B',2)] for d in days[:3]}
    prices={(s,d):100. for s in 'AB' for d in days}
    exits={k:110. for k in prices}
    result=scheduled_portfolios(sections,days,prices,prices,exits,2,schedule,lambda *a:None,
                                sell_blocks=blocked or {})
    return result,days


def test_auction_two_cash_sleeves_participate_daily():
    result,days=portfolio(TradingSchedule())
    assert result['capital_batches']==2
    assert result['rebalance_dates']==list(map(str,days[:3]))
    assert [r['values'][0] for r in result['group_curves']]==pytest.approx([1,1.05,1.1,1.155])
    assert [r['initial'] for r in result['group_turnover'] if r['initial']]==[True,True]


def test_early_sale_funds_late_purchase_without_half_cash():
    result,_=portfolio(TradingSchedule(entry_time='14:50',exit_time='10:00'))
    assert result['capital_batches']==1
    assert [r['values'][0] for r in result['group_curves']]==pytest.approx([1,1.1,1.21,1.331])


def test_blocked_sleeve_cannot_borrow_or_spend_future_exit_cash():
    result,days=portfolio(TradingSchedule(),{('A',date(2026,1,6)):'跌停'})
    assert result['group_curves'][-1]['values'][0]==pytest.approx(1.1)
    assert result['group_curves'][-1]['values'][1]==pytest.approx(1.155)
    assert result['unliquidated_positions']==0


@pytest.mark.parametrize('kwargs,batches',[
    ({'holding_days':5},6),({'holding_days':5,'signal_every':2},3),
    ({'entry_time':'14:50','exit_time':'10:00','holding_days':5},5),
    ({'entry_time':'10:00','exit_time':'10:00'},2),({'signal_every':2},1)])
def test_batch_count_is_based_on_order_and_frequency(kwargs,batches):
    assert TradingSchedule(**kwargs).capital_batches==batches


@pytest.mark.parametrize('kwargs',[{'entry_time':'12:00'},{'exit_time':'09:29'},
    {'entry_time':'14:50:01'},{'holding_days':0},{'signal_every':0},{'entry_day':2}])
def test_invalid_timing_rejected(kwargs):
    with pytest.raises(ValueError):TradingSchedule(**kwargs)


def test_next_day_labels_are_measured_from_purchase_not_signal():
    from quantstone_factor.detection import calculate
    days=[date(2026,1,5)+timedelta(days=i) for i in range(4)]
    factors=[(days[0],s,i) for i,s in enumerate('AB')]
    entries={(s,d):100. for s in 'AB' for d in days}
    exits={(s,d):float(100+i*j*10) for i,s in enumerate('AB',1) for j,d in enumerate(days)}
    result=calculate(factors,days,entries,groups=2,schedule=TradingSchedule(entry_day=1),entry_prices=entries,exit_prices=exits)
    assert result['group_mean_returns']==pytest.approx([.2,.4])
    assert result['group_curves'][0]['date']==str(days[1])
    assert result['group_curves'][-1]['date']==str(days[2])
    assert result['horizon']==1


def test_exact_minute_prices_do_not_fall_back_to_daily():
    from quantstone_factor.schedule_data import execution_prices
    d=date(2026,1,5)
    class Table:
        def to_pylist(self):return [dict(ts_code='A',trade_date=d,bar_time=145100,open=12)]
    class Client:
        def read(self,*a,**kw):
            assert kw['bar_time']==145100
            return Table()
    daily=[dict(ts_code=s,trade_date=d,open=10,close=14,high=14,vol=10,amount=13) for s in 'AB']
    adj=[dict(ts_code=s,trade_date=d,adj_factor=2) for s in 'AB']
    e,x,b,s=execution_prices(Client(),daily,adj,[],TradingSchedule(entry_time='14:50'),d,d,set('AB'),lambda *a:None)
    assert e=={('A',d):24}
    assert x['B',d]==26
    with pytest.raises(ValueError,match='没有可用分钟行情'):
        execution_prices(Client(),daily,adj,[],TradingSchedule(entry_time='14:50'),d,d,set('Z'),lambda *a:None)


def test_default_schedule_and_detection_snapshot_persist(tmp_path):
    from quantstone_factor.research import Research
    from quantstone_factor.storage import write,read
    manager=Research(tmp_path)
    try:
        factor=manager.save(FactorInput(name='timing test',code='def compute(c): pass'))
        schedule=TradingSchedule(entry_time='14:50',exit_time='10:00')
        config=DetectionInput(schedule=schedule)
        saved=manager.save_detection_defaults(factor['id'],config)
        assert saved['default_detection_schedule']==schedule.model_dump()
        assert saved['code']=='def compute(c): pass'
        path=manager.runs/'0123456789abcdef0123456789abcdef';path.mkdir()
        write(path/'run.json',dict(id=path.name,factor_id=factor['id'],name='fixture',status='completed'))
        record=manager.begin_detection(path.name,config)
        manager.save_detection_defaults(factor['id'],DetectionInput(schedule=TradingSchedule()))
        frozen=read(manager.detections/record['id']/'detection.json')
        assert frozen['schedule']==schedule.model_dump()
        assert frozen['horizon']==1
    finally:manager.close()


def test_defaults_api_preserves_code_and_validates_times(tmp_path):
    from fastapi.testclient import TestClient
    from quantstone_backtest.api import create_app
    headers={'X-Quantstone-Client':'workbench'}
    with TestClient(create_app(tmp_path/'runs',data_source='demo')) as client:
        factor=client.post('/api/factors',headers=headers,json={'name':'timing fixture','code':'def compute(c): pass'}).json()
        url=f"/api/factors/{factor['id']}/detection-defaults"
        assert client.put(url,json={'schedule':{}}).status_code==403
        assert client.put(url,headers=headers,json={'schedule':{'entry_time':'12:00'}}).status_code==422
        saved=client.put(url,headers=headers,json={'schedule':{'entry_time':'14:50','exit_time':'10:00'}})
        assert saved.status_code==200
        assert saved.json()['code']=='def compute(c): pass'
        assert saved.json()['default_detection_schedule']['entry_time']=='14:50'
        assert client.get('/api/factors/'+factor['id']).json()['default_detection_schedule']['exit_time']=='10:00'


def test_vwap_entry_uses_daily_price_and_cannot_reuse_close_sale_cash():
    from quantstone_factor.schedule_data import execution_prices
    day=date(2026,1,5)
    schedule=TradingSchedule(entry_time='vwap',exit_time='15:00',holding_days=10,signal_every=10)
    assert schedule.capital_batches==2
    assert not schedule.exit_before_entry
    class Client:
        def read(self,*a,**kw):raise AssertionError('Standard prices need no minute request')
    daily=[dict(ts_code='A',trade_date=day,open=10,close=14,vol=10,amount=13)]
    adj=[dict(ts_code='A',trade_date=day,adj_factor=2)]
    entries,exits,_,_=execution_prices(Client(),daily,adj,[],schedule,day,day,{'A'},lambda *a:None)
    assert entries['A',day]==26
    assert exits['A',day]==28
    assert TradingSchedule(entry_time='15:00',exit_time='09:30',holding_days=10,signal_every=10).capital_batches==1
