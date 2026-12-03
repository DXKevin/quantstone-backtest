import json
from pathlib import Path
import sys
import time

import pytest
from fastapi.testclient import TestClient

from quantstone_backtest.api import create_app
from quantstone_factor.models import FactorInput, RunInput
from quantstone_factor.research import Research
from quantstone_factor.storage import read, write


CODE = '''
def compute(c):
    c.warn("fixture warning")
    c.emit([
        {"symbol":"000001.SZ", "as_of":"2026-01-05T09:24:00+08:00", "available_at":"2026-01-05T09:25:00+08:00", "value":2},
        {"symbol":"000002.SZ", "as_of":"2026-01-05T09:24:00+08:00", "available_at":"2026-01-05T09:25:00+08:00", "value":None},
    ])
    c.emit([{"symbol":"000001.SZ", "as_of":"2026-01-06T09:24:00+08:00", "available_at":"2026-01-06T09:25:00+08:00", "value":4}])
'''


def wait(manager, identifier):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = manager.detail(identifier)
        if result['status'] != 'running':
            return result
        time.sleep(.05)
    pytest.fail('factor worker timed out')


def test_factor_end_to_end_and_immutable_snapshot(tmp_path):
    headers = {'X-Quantstone-Client': 'workbench'}
    with TestClient(create_app(tmp_path / 'runs', data_source='demo')) as client:
        assert client.post('/api/factors', json={'name':'test'}).status_code == 403
        factor = client.post('/api/factors', headers=headers,
                             json={'name':'fixture', 'code':CODE,
                                   'tags':[' 动量 ', '日频', '动量']}).json()
        compiled = client.post(f"/api/factors/{factor['id']}/compile", headers=headers)
        assert compiled.status_code == 200
        assert compiled.json()['ok'] is True
        assert client.get(f"/api/factors/{factor['id']}/runs").json() == []
        assert factor['tags'] == ['动量', '日频']
        assert client.get('/factors/'+factor['id']).status_code == 200
        response = client.post(f"/api/factors/{factor['id']}/runs", headers=headers,
                               json={'start':'2026-01-05','end':'2026-01-06'})
        assert response.status_code == 202, response.text
        run = response.json()
        client.put('/api/factors/'+factor['id'], headers=headers, json={'name':'changed','code':'raise RuntimeError()'})
        finished = wait(client.app.state.factors, run['id'])
        assert finished['status'] == 'completed', finished
        assert finished['summary']['mean'] == 3
        assert finished['summary']['std'] == 1
        assert finished['summary']['missing'] == 1
        assert finished['summary']['days'] == 2
        assert 'fixture warning' in finished['logs']['warning']
        rows = client.get(f"/api/factor-runs/{run['id']}/values?day=2026-01-05&page_size=1&page=2").json()
        assert rows['total'] == 2
        assert rows['items'][0]['value'] is None
        matches = client.get(f"/api/factor-runs/{run['id']}/values", params={'symbol': '000001.sZ'}).json()
        assert matches['total'] == 2
        assert {r['day'] for r in matches['items']} == {'2026-01-05', '2026-01-06'}
        assert client.get(f"/api/factor-runs/{run['id']}/values", params={'symbol': '%'}).json()['total'] == 0
        assert client.get(f"/api/factor-runs/{run['id']}/download").content[:4] == b'PAR1'
        assert len(client.get(f"/api/factors/{factor['id']}/runs").json()) == 1
        history = client.get(f"/api/factors/{factor['id']}/runs").json()[0]
        assert history['summary']['rows'] == 3
        assert history['detection_count'] == 0
        write(tmp_path / 'factor-runs' / run['id'] / 'detection-20-10.json', {'fixture': True})
        client.app.state.factors.migrate_legacy_detections()
        listed = client.get('/api/factors').json()
        assert listed[0]['run_count'] == 1
        assert listed[0]['detection_count'] == 1
        assert listed[0]['latest_run']['id'] == run['id']
        assert listed[0]['latest_run']['status'] == 'completed'
        assert client.get('/api/runs').json() == []
        snapshot = read(tmp_path / 'factor-runs' / run['id'] / 'config.json')
        assert snapshot['code'] == CODE
        assert snapshot['hashes']['factor.py']
        section = client.get(f"/api/factor-runs/{run['id']}/cross-section?day=2026-01-05").json()
        assert section['summary']['valid'] == 1
        assert section['summary']['missing'] == 1
        assert section['items'][0]['rank'] == 1
        assert section['items'][1]['rank'] is None
        assert client.get(f"/api/factor-runs/{run['id']}/cross-section?day=2026-01-04").status_code == 422


def test_factor_compile_reports_invalid_code_without_creating_run(tmp_path):
    headers = {'X-Quantstone-Client': 'workbench'}
    with TestClient(create_app(tmp_path / 'runs', data_source='demo')) as client:
        factor = client.post('/api/factors', headers=headers,
                             json={'name': 'broken', 'code': 'def compute('}).json()
        response = client.post(f"/api/factors/{factor['id']}/compile", headers=headers)
        assert response.status_code == 422
        assert 'SyntaxError' in response.text
        response = client.post(f"/api/factors/{factor['id']}/runs", headers=headers,
                               json={'start': '2026-01-01', 'end': '2026-01-05'})
        assert response.status_code == 422
        assert 'SyntaxError' in response.text
        assert client.get(f"/api/factors/{factor['id']}/runs").json() == []


def test_delete_factor_endpoint_removes_project(tmp_path):
    headers = {'X-Quantstone-Client': 'workbench'}
    with TestClient(create_app(tmp_path / 'runs', data_source='demo')) as client:
        factor = client.post('/api/factors', headers=headers,
                             json={'name': '待删除因子', 'code': CODE}).json()
        response = client.delete(f"/api/factors/{factor['id']}", headers=headers)
        assert response.status_code == 200
        assert response.json()['deleted_runs'] == 0
        assert response.json()['deleted_detections'] == 0
        assert client.get(f"/api/factors/{factor['id']}").status_code == 404


def test_factor_folders_and_domain_pages(tmp_path):
    headers = {'X-Quantstone-Client': 'workbench'}
    with TestClient(create_app(tmp_path / 'runs', data_source='demo')) as client:
        first = client.post('/api/factors', headers=headers,
                            json={'name': '动量', 'folder': ' 价量因子\\动量 '}).json()
        second = client.post('/api/factors', headers=headers,
                             json={'name': '反转', 'folder': '其他目录'}).json()
        assert first['folder'] == '价量因子/动量'
        renamed = client.post('/api/factor-folders/rename', headers=headers,
                              json={'current': '价量因子/动量', 'replacement': '价量因子/趋势'})
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()['factor_count'] == 1
        assert client.get('/api/factors/' + first['id']).json()['folder'] == '价量因子/趋势'
        conflict = client.post('/api/factor-folders/rename', headers=headers,
                               json={'current': '价量因子/趋势', 'replacement': '其他目录'})
        assert conflict.status_code == 422
        assert client.post('/api/factor-folders/rename', headers=headers,
                           json={'current': '不存在', 'replacement': '新目录'}).status_code == 404
        assert client.get('/api/factors/' + second['id']).json()['folder'] == '其他目录'
        renamed_factor = client.patch('/api/factors/' + second['id'] + '/name', headers=headers,
                                      json={'name': '  短期反转  '})
        assert renamed_factor.status_code == 200
        assert renamed_factor.json()['name'] == '短期反转'
        assert client.patch('/api/factors/' + second['id'] + '/name', headers=headers,
                            json={'name': '   '}).status_code == 422
        assert client.get('/factors/library').status_code == 200
        assert client.get('/factors/reviews').status_code == 200


@pytest.mark.parametrize('change, message', [
    ('"value":2', 'NaN'),
    ('"available_at":"2026-01-05T09:25:00+08:00"', 'available_at'),
    ('"symbol":"000002.SZ"', '重复'),
    ('"as_of":"2026-01-05T09:24:00+08:00"', '时区'),
])
def test_bad_factor_results_fail(tmp_path, change, message):
    replacements = {'NaN':'"value":float("nan")', 'available_at':'"available_at":"2026-01-05T09:00:00+08:00"',
                    '重复':'"symbol":"000001.SZ"', '时区':'"as_of":"2026-01-05T09:24:00"'}
    manager = Research(tmp_path)
    try:
        factor = manager.save(FactorInput(name='invalid', code=CODE.replace(change,replacements[message])))
        run = manager.run(factor['id'], RunInput(start='2026-01-05',end='2026-01-06'))
        result = wait(manager, run['id'])
        assert result['status'] == 'failed'
        assert message in result['logs']['error']
        assert 'summary' not in result
    finally:
        manager.close()


def test_cancel_factor_and_retain_progress(tmp_path):
    manager = Research(tmp_path)
    try:
        factor = manager.save(FactorInput(name='slow', code='import time\ndef compute(c):\n c.progress(1, 2, "waiting")\n time.sleep(60)'))
        run = manager.run(factor['id'], RunInput(start='2026-01-05',end='2026-01-06'))
        deadline = time.monotonic()+10
        while time.monotonic()<deadline and 'progress' not in manager.detail(run['id']):
            time.sleep(.05)
        assert manager.cancel(run['id'])['status'] == 'cancelled'
        assert manager.detail(run['id'])['status'] == 'cancelled'
        assert 'summary' not in manager.detail(run['id'])
    finally:
        manager.close()


def test_delete_factor_cascades_calculations_and_detections(tmp_path):
    manager = Research(tmp_path)
    try:
        factor = manager.save(FactorInput(name='delete-me', code=CODE))
        run_id, detection_id = 'a' * 32, 'b' * 32
        (manager.runs / run_id).mkdir()
        write(manager.runs / run_id / 'run.json', {
            'id': run_id, 'factor_id': factor['id'], 'status': 'completed',
            'created_at': '2026-01-01T00:00:00+00:00',
        })
        (manager.detections / detection_id).mkdir()
        write(manager.detections / detection_id / 'detection.json', {
            'id': detection_id, 'factor_id': factor['id'], 'factor_run_id': run_id,
            'status': 'completed', 'created_at': '2026-01-01T00:00:00+00:00',
        })
        result = manager.delete(factor['id'])
        assert result['deleted_runs'] == result['deleted_detections'] == 1
        assert not (manager.projects / factor['id']).exists()
        assert not (manager.runs / run_id).exists()
        assert not (manager.detections / detection_id).exists()
    finally:
        manager.close()


def test_native_protocol(tmp_path):
    executable = tmp_path / 'native-fixture'
    executable.write_text(f'#!{sys.executable}\n'+'''import json,sys
import pyarrow as pa
import pyarrow.parquet as pq
job=json.load(open(sys.argv[1]))
assert job['protocol']==1
pq.write_table(pa.Table.from_pylist([dict(symbol='000001.SZ',as_of='2026-01-05T09:24:00+08:00',available_at='2026-01-05T09:25:00+08:00',value=5.)]),job['output_path'])
''')
    executable.chmod(0o700)
    manager = Research(tmp_path / 'research')
    try:
        factor = manager.save(FactorInput(name='native',runtime='native',executable=str(executable)))
        run = manager.run(factor['id'], RunInput(start='2026-01-05',end='2026-01-06'))
        result = wait(manager, run['id'])
        assert result['status'] == 'completed', result
        assert result['summary']['mean'] == 5
        assert read(manager.runs/run['id']/'config.json')['hashes']['program']
    finally:
        manager.close()


def test_section_ties_missing_and_quantiles():
    from quantstone_factor.analysis import describe
    rows = [dict(symbol=str(i), value=v) for i,v in enumerate([0., 1., 1., 3., None])]
    result = describe(rows)
    assert result['valid'] == 4
    assert result['median'] == 1
    assert result['p10'] == pytest.approx(.3)
    assert result['p90'] == pytest.approx(2.4)
    assert rows[1]['rank'] == rows[2]['rank'] == 2.5
    assert rows[1]['group'] == rows[2]['group']
    assert rows[3]['rank'] == 1
    assert rows[4]['rank'] is None
    assert sum(g['count'] for g in result['groups']) == 4
    assert sum(b['count'] for b in result['distribution']) == 4
    assert describe([dict(symbol='a',value=None)])['median'] is None


def test_section_keeps_observation_times_separate_and_rank_before_search(tmp_path):
    code = '''
def compute(c):
    c.emit([dict(symbol=s,name='fixture '+s,as_of=t,available_at=t,value=v) for s,t,v in [
      ('A','2026-01-05T10:00:00+08:00',100),
      ('A','2026-01-05T15:00:00+08:00',1),
      ('B','2026-01-05T15:00:00+08:00',2),
    ]])
'''
    with TestClient(create_app(tmp_path / 'runs', data_source='demo')) as client:
        manager = client.app.state.factors
        f = manager.save(FactorInput(name='fixture',code=code,display_format='percent'))
        run = manager.run(f['id'],RunInput(start='2026-01-05',end='2026-01-05'))
        assert wait(manager,run['id'])['display_format'] == 'percent'
        url = f"/api/factor-runs/{run['id']}/cross-section"
        response = client.get(url,params={'symbol':'fixture A'}).json()
        assert response['summary']['rows'] == 2
        assert response['total'] == 1
        assert response['items'][0]['rank'] == 2
        assert response['items'][0]['name'] == 'fixture A'
        assert len(response['times']) == 2
        morning = client.get(url,params={'as_of':response['times'][0]}).json()
        assert morning['summary']['mean'] == 100
        assert morning['summary']['rows'] == 1


def test_factor_detection_rank_ic_direction_groups_and_missing_prices():
    from datetime import date, timedelta
    from quantstone_factor.detection import calculate
    calendar = [date(2026,1,5)+timedelta(days=i) for i in range(5)]
    factors = []
    prices = {}
    # High factor values have high two-day forward returns. One missing endpoint
    # is excluded from IC; held positions retain the last known valuation.
    for day_index, day in enumerate(calendar[:3]):
        for symbol_index, symbol in enumerate(['A','B','C','D']):
            factors.append((day,symbol,float(symbol_index)))
            prices[(symbol,day)] = 100+day_index*(symbol_index+1)*2
    prices[('A',calendar[3])] = 100
    prices[('B',calendar[3])] = 106
    prices[('C',calendar[3])] = 112
    prices[('D',calendar[3])] = 118
    prices[('A',calendar[4])] = 100
    prices[('B',calendar[4])] = 110
    prices[('C',calendar[4])] = 120
    # D deliberately lacks the last label price.
    result = calculate(factors,calendar,prices,horizon=2,groups=2)
    assert result['direction'] == 1
    assert result['observations'] == 3
    assert result['ic'][0]['value'] == pytest.approx(1)
    assert result['ic'][-1]['samples'] == 3
    assert result['excluded_prices'] == 1
    assert len(result['group_curves']) == 5
    assert len(result['group_annualized']) == 2
    assert result['group_curves'][-1]['values'][1] > result['group_curves'][-1]['values'][0]


def test_factor_detection_reverses_negative_ic_and_rejects_short_labels():
    from datetime import date, timedelta
    from quantstone_factor.detection import calculate
    days = [date(2026,1,5)+timedelta(days=i) for i in range(3)]
    factors = [(days[0],symbol,value) for symbol,value in [('A',1),('B',2),('C',3)]]
    prices = {(symbol,days[0]):100 for symbol in 'ABC'} | {
        ('A',days[1]):103,('B',days[1]):102,('C',days[1]):101,
        ('A',days[2]):106,('B',days[2]):104,('C',days[2]):102,
    }
    result = calculate(factors,days,prices,horizon=2,groups=3)
    assert result['mean_ic'] == pytest.approx(-1)
    assert result['direction'] == -1
    assert result['cumulative_ic'][-1]['value'] == pytest.approx(1)
    with pytest.raises(ValueError,match='没有可计算'):
        calculate(factors,days[:2],prices,horizon=2,groups=3)


def test_factor_detection_api_keeps_immutable_history(tmp_path, monkeypatch):
    import sys
    import types
    import pyarrow as pa
    headers = {'X-Quantstone-Client': 'workbench'}
    code = '''
def compute(c):
 for day in ['2026-01-05','2026-01-06']:
  c.emit([dict(symbol=s,as_of=day+'T15:00:00+08:00',available_at=day+'T15:00:00+08:00',value=v) for s,v in [('A',1),('B',2),('C',3)]])
'''
    class Labels:
        calls = 0
        def __init__(self, *args, **kwargs): pass
        def coverage(self, dataset): return {'last_partition':'2026-01-07'}
        def read(self, dataset, **kwargs):
            Labels.calls += 1
            if dataset.endswith('trade_cal'):
                return pa.Table.from_pylist([dict(exchange='SSE',cal_date=date,is_open=1) for date in [
                    __import__('datetime').date(2026,1,5),__import__('datetime').date(2026,1,6),__import__('datetime').date(2026,1,7)]])
            field = 'close' if dataset.endswith('daily') else 'adj_factor'
            rows=[]
            for i,day in enumerate([__import__('datetime').date(2026,1,5),__import__('datetime').date(2026,1,6),__import__('datetime').date(2026,1,7)]):
                for j,symbol in enumerate('ABC'):
                    rows.append(dict(ts_code=symbol,trade_date=day,**{field:(100+i*j if field=='close' else 1)}))
            return pa.Table.from_pylist(rows)
    sdk = types.ModuleType('quantstone_sdk')
    sdk.QuantStoneClient = Labels
    monkeypatch.setitem(sys.modules, 'quantstone_sdk', sdk)
    # This test covers diagnostic results/history with an in-process SDK fixture.
    # Process isolation and asynchronous HTTP behavior are tested separately below.
    def fixture_start(self, identifier, config):
        from quantstone_factor.api import calculate_detection
        record = self.begin_detection(identifier, config)
        return self.finish_detection(record['id'], calculate_detection(self.runs / identifier, config.horizon, config.groups))
    monkeypatch.setattr(Research, 'start_detection', fixture_start)
    with TestClient(create_app(tmp_path/'runs',data_source='demo')) as client:
        manager=client.app.state.factors
        factor=manager.save(FactorInput(name='detect',code=code))
        run=manager.run(factor['id'],RunInput(start='2026-01-05',end='2026-01-06'))
        assert wait(manager,run['id'])['status']=='completed'
        url=f"/api/factor-runs/{run['id']}/detections"
        first=client.post(url,headers=headers,json={'horizon':1,'groups':3})
        assert first.status_code==202,first.text
        first_record=first.json()
        assert first_record['status']=='completed'
        assert first_record['record_number']==1
        assert first_record['metrics']['mean_ic']==first_record['result']['mean_ic']
        assert first_record['result']['observations']==2
        assert first_record['result']['groups']==3
        assert first_record['result']['group_return_horizon']==1
        assert first_record['result']['methodology_version']==2
        calls=Labels.calls
        second=client.post(url,headers=headers,json={'horizon':1,'groups':3})
        assert second.status_code==202,second.text
        second_record=second.json()
        assert second_record['id']!=first_record['id']
        assert second_record['record_number']==2
        assert Labels.calls>calls
        history=client.get(url).json()
        assert [row['id'] for row in history]==[second_record['id'],first_record['id']]
        detail=client.get('/api/factor-detections/'+first_record['id']).json()
        assert detail['result']==first_record['result']
        calls=Labels.calls
        legacy=client.get(f"/api/factor-runs/{run['id']}/detection?horizon=1&groups=3")
        assert legacy.status_code==200
        assert legacy.json()==second_record['result']
        assert Labels.calls==calls
        assert client.get('/api/factors').json()[0]['detection_count']==2


def test_factor_copy_is_independent_and_has_no_history(tmp_path):
    headers = {'X-Quantstone-Client': 'workbench'}
    with TestClient(create_app(tmp_path / 'runs', data_source='demo')) as client:
        original = client.post('/api/factors', headers=headers, json={
            'name': '动量', 'code': CODE, 'params': {'lookback': 20},
            'folder': '价量', 'tags': ['动量'], 'description': 'test',
        }).json()
        source = Path(original['directory'])
        (source / 'helper.py').write_text('VALUE = 20')
        (source / 'data').mkdir()
        (source / 'data' / 'input.py').write_text('private dataset')
        endpoint = f"/api/factors/{original['id']}/copy"
        assert client.post(endpoint).status_code == 403
        response = client.post(endpoint, headers=headers)
        assert response.status_code == 201
        copied = response.json()
        assert copied['id'] != original['id']
        assert copied['name'] == '动量 · 副本'
        for key in ['code', 'params', 'folder', 'tags', 'description']:
            assert copied[key] == original[key]
        assert (Path(copied['directory']) / 'helper.py').read_text() == 'VALUE = 20'
        assert not (Path(copied['directory']) / 'data').exists()
        assert client.get(f"/api/factors/{copied['id']}/runs").json() == []
        updated = dict(copied, params={'lookback': 60}, code='def compute(c): pass')
        assert client.put(f"/api/factors/{copied['id']}", headers=headers, json=updated).status_code == 200
        assert client.get(f"/api/factors/{original['id']}").json()['params'] == {'lookback': 20}
        assert client.get(f"/api/factors/{original['id']}").json()['code'] == CODE
        assert client.post(endpoint, headers=headers).json()['name'] == '动量 · 副本 2'


def test_detection_holds_shares_and_rebalances_on_market_calendar():
    from datetime import date, timedelta
    from quantstone_factor.detection import calculate
    days = [date(2026,1,5)+timedelta(days=i) for i in range(5)]
    factors = [(day,symbol,rank) for day in days[:3] for symbol,rank in
               [('A',0 if day == days[0] else 3),('B',1),('C',2),('D',3 if day == days[0] else 0)]]
    paths = {'A':[100,200,100,100,100], 'B':[100,100,200,200,200],
             'C':[100,100,100,100,100], 'D':[100,100,100,200,300]}
    prices = {(symbol,day):path[i] for symbol,path in paths.items() for i,day in enumerate(days)}
    result = calculate(factors,days,prices,horizon=2,groups=2)
    assert result['rebalance_dates'] == [str(days[0]),str(days[2])]
    assert result['group_curves'][0]['values'] == [1,1]
    # Fixed shares: A doubles then halves while B doubles; no daily equal-weight reset.
    assert result['group_curves'][2]['values'][0] == pytest.approx(1.5)
    assert result['group_curves'][-1]['values'][0] == pytest.approx(3.0)
    assert result['group_return_horizon'] == 2
    assert result['methodology_version'] == 2
    assert result['group_mean_returns'][0] == pytest.approx((.5+1+1)/3)
    daily = calculate(factors,days,prices,horizon=1,groups=2)
    assert daily['rebalance_dates'] == [str(d) for d in days[:3]]
    assert daily['group_curves'][2]['values'][0] != pytest.approx(1.5)


def test_detection_missing_future_price_does_not_change_initial_group():
    from datetime import date, timedelta
    from quantstone_factor.detection import calculate
    days = [date(2026,1,5)+timedelta(days=i) for i in range(3)]
    factors = [(days[0],s,i) for i,s in enumerate('ABCD')]
    prices = {(s,d):100 for s in 'ABCD' for d in days}
    prices[('A',days[1])] = 200
    del prices[('A',days[2])]
    prices[('B',days[2])] = 120
    prices[('D',days[2])] = 140
    result = calculate(factors,days,prices,horizon=2,groups=2)
    assert result['group_curves'][-1]['values'][0] == pytest.approx(1.6)
    assert result['valuation_missing_samples'] == 1
    assert result['group_mean_returns'][0] == pytest.approx(.2)
    assert result['excluded_prices'] == 1


def test_factor_turnover_accounts_for_weight_drift_and_excludes_initial():
    from datetime import date, timedelta
    from quantstone_factor.detection import calculate
    days = [date(2026,1,5)+timedelta(days=i) for i in range(4)]
    factors = [(day,s,i) for day in days[:3] for i,s in enumerate('ABCD')]
    prices = {(s,d):100 for s in 'ABCD' for d in days}
    for d in days[1:]: prices[('A',d)] = 200
    result = calculate(factors,days,prices,horizon=1,groups=2)
    assert result['group_turnover'][0]['initial']
    assert result['group_turnover'][0]['values'] == [1,1]
    # Unchanged membership still needs rebalancing from 2/3,1/3 to 1/2,1/2.
    assert result['group_turnover'][1]['values'][0] == pytest.approx(1/6)
    assert result['group_turnover_mean'][0] == pytest.approx(1/12)
    assert result['group_turnover_annualized'][0] == pytest.approx((1/6)*252/3)
    assert result['group_turnover_mean'][1] == 0
    once = calculate(factors[:4],days,prices,horizon=2,groups=2)
    assert once['group_turnover_mean'] == [None,None]
    assert once['group_turnover_annualized'] == [None,None]


def test_factor_turnover_complete_replacement():
    from datetime import date, timedelta
    from quantstone_factor.detection import calculate
    days = [date(2026,1,5)+timedelta(days=i) for i in range(3)]
    factors = [(day,s,i if day == days[0] else 3-i) for day in days[:2] for i,s in enumerate('ABCD')]
    prices = {(s,d):100+j*i for j,s in enumerate('ABCD') for i,d in enumerate(days)}
    result = calculate(factors,days,prices,horizon=1,groups=2)
    assert result['group_turnover_mean'] == pytest.approx([1,1])


def test_factor_record_numbers_backfill_and_survive_restart(tmp_path):
    from quantstone_factor.research import Research
    from quantstone_factor.storage import write, read
    for identifier,created in [('a'*32,'2026-01-02'),('b'*32,'2026-01-01')]:
        path=tmp_path/'factor-runs'/identifier
        path.mkdir(parents=True)
        write(path/'run.json',dict(id=identifier,status='completed',created_at=created))
    path=tmp_path/'factor-detections'/('c'*32)
    path.mkdir(parents=True)
    write(path/'detection.json',dict(id='c'*32,status='completed',created_at='2026-01-03'))
    write(path/'result.json',dict(mean_ic=.12,icir=.4,positive_ratio=.6,direction=1,observations=20))
    manager=Research(tmp_path)
    assert read(tmp_path/'factor-runs'/('b'*32)/'run.json')['record_number']==1
    assert read(tmp_path/'factor-runs'/('a'*32)/'run.json')['record_number']==2
    assert read(path/'detection.json')['metrics']['mean_ic']==.12
    assert manager.next_record_number('C')==3
    manager.close()
    manager=Research(tmp_path)
    assert manager.next_record_number('C')==4
    assert read(path/'detection.json')['record_number']==1
    manager.close()


def test_section_paging_reuses_snapshot(tmp_path, monkeypatch):
    import quantstone_factor.api as api
    with TestClient(create_app(tmp_path/'runs', data_source='demo')) as client:
        manager = client.app.state.factors
        factor = manager.save(FactorInput(name='cache', code=CODE))
        run = manager.run(factor['id'], RunInput(start='2026-01-05', end='2026-01-06'))
        assert wait(manager, run['id'])['status'] == 'completed'
        url = f"/api/factor-runs/{run['id']}/cross-section"
        first = client.get(url, params={'day':'2026-01-05','page_size':1}).json()
        def unexpected(*args):
            raise AssertionError('pagination recomputed statistics')
        monkeypatch.setattr(api, 'describe', unexpected)
        second = client.get(url, params={'day':'2026-01-05','page_size':1,'page':2}).json()
        assert first['summary'] == second['summary']
        assert first['items'][0]['symbol'] != second['items'][0]['symbol']
        assert second['total'] == 2


def test_detection_background_does_not_block_api(tmp_path, monkeypatch):
    import subprocess
    import quantstone_factor.research as research
    original = subprocess.Popen
    with TestClient(create_app(tmp_path/'runs', data_source='demo')) as client:
        manager = client.app.state.factors
        factor = manager.save(FactorInput(name='async', code=CODE))
        run = manager.run(factor['id'], RunInput(start='2026-01-05', end='2026-01-06'))
        assert wait(manager, run['id'])['status'] == 'completed'
        def slow_process(command, **kwargs):
            assert 'quantstone_factor.detection_worker' in command
            directory = command[-2]
            script = "import time,json,pathlib;time.sleep(2);pathlib.Path(" + repr(directory) + ", 'result.json').write_text(json.dumps({'mean_ic':0.2}))"
            return original([sys.executable, '-c', script], **kwargs)
        monkeypatch.setattr(research.subprocess, 'Popen', slow_process)
        headers={'X-Quantstone-Client':'workbench'}
        url=f"/api/factor-runs/{run['id']}/detections"
        started=time.monotonic()
        response=client.post(url, headers=headers, json={'horizon':1,'groups':2})
        assert response.status_code == 202
        record=response.json()
        assert record['status']=='running'
        assert client.get('/api/factors').status_code==200
        assert client.get('/strategies').status_code==200
        assert time.monotonic()-started < 1.5
        assert client.post(url, headers=headers, json={'horizon':1,'groups':2}).json()['id']==record['id']
        assert client.get(url).json()[0]['status']=='running'
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            detail=client.get('/api/factor-detections/'+record['id']).json()
            if detail['status']!='running': break
            time.sleep(.05)
        assert detail['status']=='completed'
        assert detail['result']['mean_ic']==.2


def test_detection_restart_marks_orphan_interrupted(tmp_path):
    directory=tmp_path/'factor-detections'/('a'*32)
    write(directory/'detection.json',dict(id='a'*32,status='running',created_at='2026-01-01'))
    manager=Research(tmp_path)
    assert manager.detection_detail('a'*32)['status']=='interrupted'
    manager.close()


def test_active_factor_tasks_include_both_kinds_without_results(tmp_path):
    from quantstone_factor.models import DetectionInput
    with TestClient(create_app(tmp_path/'runs', data_source='demo')) as client:
        manager=client.app.state.factors
        factor=manager.save(FactorInput(name='任务汇总',code=CODE))
        calculation=manager.run(factor['id'],RunInput(start='2026-01-05',end='2026-01-06'))
        assert wait(manager,calculation['id'])['status']=='completed'
        detection=manager.begin_detection(calculation['id'],DetectionInput(horizon=5,groups=5))
        path=manager.runs/calculation['id']
        metadata=read(path/'run.json');metadata['status']='running';write(path/'run.json',metadata)
        write(path/'progress.json',dict(stage='computing',completed=4,total=10))
        detection_path=manager.detections/detection['id']
        write(detection_path/'progress.json',dict(stage='计算 Rank IC',completed=20,total=100))
        (detection_path/'result.json').write_text('must not read result files')
        with manager.lock:
            manager.active[calculation['id']]=None
            manager.active_detections[detection['id']]=None
        try:
            tasks=client.get('/api/factor-tasks').json()
            assert len(tasks)==2
            by_kind={task['kind']:task for task in tasks}
            assert by_kind['calculation']['progress']['completed']==4
            assert by_kind['detection']['run_id']==calculation['id']
            assert by_kind['detection']['factor_name']=='任务汇总'
            assert by_kind['detection']['progress']['total']==100
            assert all('result' not in task and 'logs' not in task for task in tasks)
            metadata['status']='completed';write(path/'run.json',metadata)
            assert len(client.get('/api/factor-tasks').json())==1
        finally:
            with manager.lock:
                manager.active.pop(calculation['id'],None)
                manager.active_detections.pop(detection['id'],None)
        assert client.get('/api/factor-tasks').json()==[]


@pytest.mark.parametrize('suffix', ['', 'x', 'xx', 'xxx'])
def test_factor_log_tail_preserves_utf8_and_complete_lines(tmp_path, suffix):
    from quantstone_factor.storage import tail
    path=tmp_path/'normal.log'
    line='2026-12-02 原始快照323,172条；输出5,351只，有效4,683只。\n'
    path.write_text(line*1000+suffix, encoding='utf-8')
    result=tail(path)
    assert '\ufffd' not in result
    assert result.startswith('2026-12-02')
    assert result.endswith(suffix if suffix else '\n')


def test_factor_log_tail_partial_write_and_long_single_line(tmp_path):
    from quantstone_factor.storage import tail
    path=tmp_path/'normal.log'
    assert tail(path)==''
    path.write_bytes('日志正常\n'.encode()+'中文'.encode()[:2])
    assert tail(path)=='日志正常\n'
    path.write_text('中文'*20000, encoding='utf-8')
    result=tail(path)
    assert result and '\ufffd' not in result
    assert set(result)<=set('中文')


def test_project_snapshot_multifile_native_and_exclusions(tmp_path):
    from quantstone_factor import snapshot
    import zipfile
    project = tmp_path / 'project'
    native = tmp_path / 'rust'
    run = tmp_path / 'run'
    project.mkdir(); native.mkdir(); run.mkdir()
    (project / 'factor.py').write_text(CODE)
    (native / 'src').mkdir()
    (native / 'src/main.rs').write_text('fn main() {}')
    (native / 'Cargo.toml').write_text('[package]\nname="fixture"')
    (native / 'Cargo.lock').write_text('version = 4')
    (native / 'target').mkdir()
    (native / 'target/generated.rs').write_text('excluded')
    (native / 'data').mkdir()
    (native / 'data/source.py').write_text('excluded')
    (native / 'external.rs').symlink_to(project / 'factor.py')
    factor = dict(runtime='native', source_directory=str(native), build_command='cargo build --release')
    hashes = snapshot.capture(project, run, factor)
    assert set(hashes) == {'factor.py', 'native/Cargo.toml', 'native/Cargo.lock', 'native/src/main.rs'}
    (native / 'src/main.rs').write_text('changed')
    assert snapshot.source_file(run, 'native/src/main.rs') == 'fn main() {}'
    with pytest.raises(ValueError):
        snapshot.source_file(run, '../config.json')
    write(run / 'config.json', dict(factor, params={}))
    (run / 'values.parquet').write_bytes(b'never include')
    archive = tmp_path / 'snapshot.zip'
    snapshot.archive(run, archive)
    with zipfile.ZipFile(archive) as z:
        assert 'source/native/Cargo.lock' in z.namelist()
        assert 'values.parquet' not in z.namelist()


def test_snapshot_routes_and_copy_old_source(tmp_path):
    import io
    import zipfile
    headers = {'X-Quantstone-Client': 'workbench'}
    with TestClient(create_app(tmp_path / 'runs', data_source='demo')) as client:
        factor = client.post('/api/factors', headers=headers, json={'name':'snapshot', 'code': CODE}).json()
        result = client.post(f"/api/factors/{factor['id']}/runs", headers=headers,
                             json={'start':'2026-01-05', 'end':'2026-01-06'}).json()
        wait(client.app.state.factors, result['id'])
        base = f"/api/factor-runs/{result['id']}/snapshot"
        client.put('/api/factors/'+factor['id'], headers=headers, json={'name':'changed','code':'changed'})
        assert client.get(base).json()['files'][0]['path'] == 'factor.py'
        assert client.get(base+'/file', params={'path':'factor.py'}).json()['content'] == CODE
        assert client.get(base+'/file', params={'path':'../config.json'}).status_code == 422
        copied = client.post(base+'/copy', headers=headers).json()
        assert copied['id'] != factor['id']
        assert copied['code'] == CODE
        assert client.get('/api/factors/'+copied['id']+'/runs').json() == []
        with zipfile.ZipFile(io.BytesIO(client.get(base+'/download').content)) as z:
            assert z.read('source/factor.py').decode() == CODE
        (client.app.state.factors.runs / result['id'] / 'snapshot.json').unlink()
        assert client.get(base).json()['manifest']['version'] == 0


def test_universe_uses_historical_st_names_and_exchange():
    from quantstone_factor.universe import Universe
    names = [dict(ts_code='000001.SZ', name='正常名称', start_date='2020-01-01', end_date='2020-06-30'),
             dict(ts_code='000001.SZ', name='*ST测试', start_date='2020-07-01', end_date='2021-01-01'),
             dict(ts_code='000001.SZ', name='恢复名称', start_date='2021-01-02', end_date=None)]
    u=Universe({'exclude_st':True,'exclude_bj':True}, names)
    assert u.allows('000001.SZ','2020-06-30')
    assert not u.allows('000001.SZ','2020-07-01')
    assert not u.allows('000001.SZ','2021-01-01')
    assert u.allows('000001.SZ','2021-01-02')
    assert not u.allows('920001.BJ','2021-01-02')
    assert not u.allows('000002.SZ','2021-01-02')
    assert u.rejected['历史名称缺失']==1
    assert Universe().allows('920001.BJ','2021-01-02')


def test_universe_filters_native_output_and_preserves_schema(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from quantstone_factor.universe import Universe, filter_output
    values=[dict(symbol=s,as_of='2026-01-05T15:00:00+08:00',available_at='2026-01-05T15:01:00+08:00',value=1.) for s in ('000001.SZ','920001.BJ')]
    pq.write_table(pa.Table.from_pylist(values),tmp_path/'output.parquet')
    filter_output(tmp_path,{},Universe({'exclude_bj':True}))
    assert pq.read_table(tmp_path/'output.parquet').to_pylist()==values[:1]


def test_run_snapshots_and_applies_factor_universe(tmp_path):
    manager=Research(tmp_path)
    try:
        factor=manager.save(FactorInput(name='pool',code=CODE.replace('000002.SZ','920001.BJ'),universe={'exclude_bj':True}))
        run=manager.run(factor['id'],RunInput(start='2026-01-05',end='2026-01-06'))
        result=wait(manager,run['id'])
        assert result['status']=='completed'
        assert result['summary']['rows']==2
        assert read(manager.runs/run['id']/'config.json')['universe']['exclude_bj']
        assert '北交所' in result['logs']['normal']
    finally:
        manager.close()


def test_open_vwap_labels_and_nonoverlapping_capital():
    from datetime import date, timedelta
    from quantstone_factor.detection import calculate
    days=[date(2026,1,5)+timedelta(days=i) for i in range(5)]
    factors=[(day,symbol,value) for day in days[:4] for symbol,value in [('A',1),('B',2)]]
    opens={(s,d):100. for s in ('A','B') for d in days}
    closes={(s,d):100. for s in ('A','B') for d in days}
    exits={(s,d):110. if s=='A' else 120. for s in ('A','B') for d in days}
    result=calculate(factors,days,closes,horizon=1,groups=2,return_label='open_vwap',entry_prices=opens,exit_prices=exits)
    assert result['mean_ic']==pytest.approx(1)
    assert result['group_mean_returns']==pytest.approx([.1,.2])
    assert result['group_curves'][-1]['values']==pytest.approx([1.21,1.44])
    assert result['rebalance_dates']==[str(days[0]),str(days[2])]
    assert result['methodology_version']==4
    assert len(result['group_returns'])==4
    assert result['group_turnover_annualized'][0]==pytest.approx(3*252/4)
    assert result['group_curves'][0]['values']==[1.,1.]


def test_next_open_label_uses_next_open_and_counts_first_day_return():
    from datetime import date,timedelta
    from quantstone_factor.detection import calculate
    days=[date(2026,1,5)+timedelta(days=i) for i in range(3)]
    factors=[(days[0],s,v) for s,v in [('A',1),('B',2)]]
    opens={(s,d):50. for s in ('A','B') for d in days}
    closes={(s,d):(55. if s=='A' else 60.) for s in ('A','B') for d in days}
    result=calculate(factors,days,closes,horizon=1,groups=2,return_label='next_open_close',entry_prices=opens,exit_prices=closes)
    assert result['group_curves'][0]['date']==str(days[1])
    assert result['group_curves'][0]['values']==pytest.approx([1.1,1.2])
    assert result['group_mean_returns']==pytest.approx([.1,.2])


def test_return_label_available_time_and_vwap_units():
    from datetime import date
    from quantstone_factor.return_labels import eligible, price_maps
    day=date(2026,1,5)
    assert eligible('2026-01-05T09:25:00+08:00',day,'open_vwap')
    assert not eligible('2026-01-05T15:01:00+08:00',day,'open_vwap')
    assert not eligible('2026-01-05T01:31:00+00:00',day,'open_vwap')
    maps=price_maps([dict(ts_code='A',trade_date=day,close=12,open=10,amount=1100,vol=1000)],
                    [dict(ts_code='A',trade_date=day,adj_factor=2)])
    assert maps['vwap']['A',day]==22
    assert maps['open']['A',day]==20
    assert maps['close']['A',day]==24


def test_open_portfolio_missing_exit_is_not_fabricated():
    from datetime import date,timedelta
    from quantstone_factor.detection import calculate
    days=[date(2026,1,5)+timedelta(days=i) for i in range(3)]
    factors=[(days[0],s,v) for s,v in [('A',1),('B',2),('C',3)]]
    opens={(s,d):100. for s in ('A','B','C') for d in days}
    exits={('A',days[1]):110.,('B',days[1]):120.}
    result=calculate(factors,days,opens,horizon=1,groups=2,return_label='open_vwap',entry_prices=opens,exit_prices=exits)
    assert result['unliquidated_positions']==1
    assert any(w['symbol']=='C' for w in result['missing_market_warnings'])


def test_detection_records_keep_return_label(tmp_path):
    from quantstone_factor.models import DetectionInput
    manager=Research(tmp_path)
    try:
        f=manager.save(FactorInput(name='labels',code=CODE))
        run=manager.run(f['id'],RunInput(start='2026-01-05',end='2026-01-06'))
        wait(manager,run['id'])
        record=manager.begin_detection(run['id'],DetectionInput(horizon=1,groups=5,return_label='open_vwap'))
        assert read(manager.detections/record['id']/'detection.json')['return_label']=='open_vwap'
        assert manager.detection_history(run['id'])[0]['label_version']==1
        assert DetectionInput().return_label=='close_close'
        with pytest.raises(ValueError):
            DetectionInput(return_label='unknown')
    finally:
        manager.close()


def test_suspended_exit_locks_cash_until_resume():
    from datetime import date, timedelta
    from quantstone_factor.return_labels import open_portfolios
    days=[date(2024,1,8)+timedelta(days=i) for i in range(6)]
    sections={d:[('A',1),('B',2)] for d in days[:5]}
    prices={(s,d):100. for s in ('A','B') for d in days}
    exits=dict(prices)
    for d in days[1:3]:
        exits.pop(('A',d))
        prices.pop(('A',d))
    exits['A',days[3]]=120.
    result=open_portfolios(sections,days,prices,prices,exits,1,2,'open_vwap',lambda *a:None,
                           {('A',d) for d in days[1:3]})
    assert result['suspension_delayed_exits']==1
    assert result['group_curves'][2]['values'][0]==1.
    assert result['group_curves'][3]['values'][0]==pytest.approx(1.2)
    assert result['group_curves'][-1]['values'][0]==pytest.approx(1.2)
    assert result['group_turnover'][2]['values'][0]==0. # no settled cash on second entry
    assert result['unliquidated_positions']==0


def test_suspended_exit_at_end_remains_in_nav():
    from datetime import date, timedelta
    from quantstone_factor.return_labels import open_portfolios
    days=[date(2024,1,8)+timedelta(days=i) for i in range(2)]
    prices={(s,d):100. for s in ('A','B') for d in days}
    exits={('B',days[1]):110.}
    result=open_portfolios({days[0]:[('A',1),('B',2)]},days,prices,prices,exits,1,2,
                           'open_vwap',lambda *a:None,{('A',days[1])})
    assert result['unliquidated_positions']==1
    assert result['group_curves'][-1]['values']==pytest.approx([1.,1.1])


def test_suspension_label_is_missing_not_resume_return():
    from datetime import date, timedelta
    from quantstone_factor.detection import calculate
    days=[date(2024,1,8)+timedelta(days=i) for i in range(3)]
    factors=[(days[0],s,v) for s,v in [('A',1),('B',2),('C',3)]]
    prices={(s,d):100. for s in ('A','B','C') for d in days}
    exits={('B',days[1]):110.,('C',days[1]):120.,('A',days[2]):300.}
    result=calculate(factors,days,prices,horizon=1,groups=2,return_label='open_vwap',
                     entry_prices=prices,exit_prices=exits,suspensions={('A',days[1])})
    assert result['suspension_missing_labels']==1
    assert result['ic'][0]['samples']==2
    assert result['group_mean_returns']==pytest.approx([.1,.2])
    assert result['unliquidated_positions']==1


@pytest.mark.parametrize('label',['open_vwap','close_close'])
def test_delisting_writeoff_is_dated_disclosed_and_not_a_sale(label):
    from datetime import date, timedelta
    from quantstone_factor.detection import calculate
    days=[date(2024,4,17)+timedelta(days=i) for i in range(4)]
    factors=[(d,s,v) for d in days[:3] for s,v in [('A',1),('B',2),('C',3),('D',4)]]
    prices={(s,d):100.+i*(j+1) for i,d in enumerate(days) for j,s in enumerate('ABCD')}
    result=calculate(factors,days,prices,horizon=1,groups=2,return_label=label,
                     entry_prices=prices,exit_prices=prices,delistings={'A':days[1]})
    events=result['delisting_writeoffs']
    assert len(events)==1
    assert events[0]==dict(date=str(days[1]),symbol='A',group=1,loss_nav=.5)
    assert result['delisting_missing_labels']==3
    assert result['group_curves'][1]['values'][0]==pytest.approx(.51)
    assert result['ic'][0]['samples']==3
    assert result['group_curves'][-1]['values'][0]<.6


def test_delisting_zero_equity_and_suspension_precedence():
    from datetime import date,timedelta
    from quantstone_factor.return_labels import open_portfolios
    days=[date(2024,4,17)+timedelta(days=i) for i in range(2)]
    prices={(s,d):100. for s in 'AB' for d in days}
    r=open_portfolios({days[0]:[('A',1),('B',2)]},days,prices,prices,prices,1,2,'open_vwap',
                      lambda *a:None,{('A',days[1])},{'A':days[1]})
    assert r['group_curves'][-1]['values']==[0.,1.]
    assert r['group_annualized'][0]==-1.
    assert r['unliquidated_positions']==0
    assert r['group_turnover'][-1]['values'][0]==0.


def test_market_status_confirmation_scoped_and_auditable(tmp_path):
    from datetime import date
    import json
    from quantstone_factor.market_overrides import confirmed_suspensions
    row=dict(symbol='603056.SH',date='2026-01-12',status='full_day_suspension',
             reason='用户核实全天停牌',confirmed_at='2026-12-02T06:00:00+00:00')
    (tmp_path/'market-status-overrides.json').write_text(json.dumps([row]))
    start,end=date(2026,1,9),date(2026,1,14)
    assert confirmed_suspensions(tmp_path,start,end,{'603056.SH'})==[row]
    assert confirmed_suspensions(tmp_path,start,end,{'OTHER'})==[]
    assert confirmed_suspensions(tmp_path,date(2026,1,13),end,{'603056.SH'})==[]


def test_stratification_common_sections_years_and_raw_direction():
    from quantstone_factor.detection import stratification
    rows=[dict(date='2024-01-02',values=[.01,.02,.03]),
          dict(date='2024-01-03',values=[None,.8,.9]),
          dict(date='2025-01-02',values=[.03,.02,.01])]
    r=stratification(rows,3)
    assert r['samples']==2 and r['excluded']==1
    assert r['spread']==pytest.approx(0)
    assert r['win_ratio']==.5
    assert r['yearly'][0]['monotonicity']==pytest.approx(1)
    assert r['yearly'][0]['adjacent_ratio']==1
    assert r['yearly'][1]['monotonicity']==pytest.approx(-1)
    assert r['yearly'][1]['adjacent_ratio']==0
    assert r['yearly'][1]['spread']==pytest.approx(-.02)
    assert stratification([dict(date='2024-01-01',values=[None,None])],2)['monotonicity'] is None
    flat=stratification([dict(date='2024-01-01',values=[.1,.1])],2)
    assert flat['monotonicity'] is None and flat['win_ratio']==0


def test_missing_raw_bar_suspension_with_conflict_is_disclosed():
    from datetime import date
    from quantstone_factor.market_overrides import resolve_suspensions
    day=date(2020,7,8)
    records=[dict(ts_code=s,trade_date=day,suspend_type=t,suspend_timing='09:30-10:00')
             for s,t in [('A','S'),('A','R'),('B','R'),('C','S'),('C','R'),('D','S')]]
    suspended,warnings=resolve_suspensions(records,{('C',day)},{'A','B','C','D'})
    assert suspended=={('A',day),('D',day)}
    assert len(warnings)==1 and warnings[0]['symbol']=='A'
    assert [r['type'] for r in warnings[0]['records']]==['S','R']
    assert resolve_suspensions(records,set(),{'UNRELATED'})==(set(),[])


@pytest.mark.parametrize('label',['open_vwap','close_close'])
def test_unexplained_missing_quotes_lock_capital_then_resume(label):
    from datetime import date,timedelta
    from quantstone_factor.detection import calculate
    days=[date(2024,1,8)+timedelta(days=i) for i in range(6)]
    factors=[(d,s,v) for d in days[:5] for s,v in [('A',1),('B',2),('C',3),('D',4)]]
    prices={(s,d):100.+j for d in days for j,s in enumerate('ABCD')}
    for d in days[1:3]:
        del prices['A',d]
    prices['A',days[3]]=120.
    result=calculate(factors,days,prices,horizon=1,groups=2,return_label=label,
                     entry_prices=prices,exit_prices=prices)
    assert result['group_curves'][2]['values'][0]==pytest.approx(1.)
    assert result['group_curves'][3]['values'][0]==pytest.approx(1.1)
    warnings=result['missing_market_warnings']
    assert any(w['symbol']=='A' and w['date']==str(days[1]) for w in warnings)
    assert result['missing_market_policy']=='assume_suspended_and_warn'


def test_limit_constraints_use_execution_time_and_raw_prices():
    from datetime import date
    from quantstone_factor.return_labels import trading_constraints
    day=date(2026,1,5)
    rows=[dict(ts_code='A',trade_date=day,open=11,high=11,close=10),
          dict(ts_code='B',trade_date=day,open=9,high=10,close=9),
          dict(ts_code='C',trade_date=day,open=9,high=9,close=9)]
    limits=[dict(ts_code=s,trade_date=day,up_limit=11,down_limit=9) for s in 'ABC']
    buys,sells=trading_constraints(rows,limits,'open_vwap')
    assert set(buys)=={('A',day)}  # Open limit-up blocked even if it later opens.
    assert set(sells)=={('C',day)}  # Intraday recovery allows VWAP exit.
    buys,sells=trading_constraints(rows,limits,'next_open_close')
    assert set(sells)=={('B',day),('C',day)}


@pytest.mark.parametrize('label',['open_vwap','close_close'])
def test_limits_leave_cash_and_preserve_ic_and_layering(label):
    from datetime import date,timedelta
    from quantstone_factor.detection import calculate
    days=[date(2026,1,5)+timedelta(days=i) for i in range(3)]
    factors=[(days[0],s,i) for i,s in enumerate('ABCD')]
    prices={(s,d):100.+i*j*10 for i,s in enumerate('ABCD',1) for j,d in enumerate(days)}
    args=dict(horizon=1,groups=2,return_label=label)
    plain=calculate(factors,days,prices,**args)
    blocked=calculate(factors,days,prices,buy_blocks={('A',days[0]):'涨停'},**args)
    for key in ('ic','group_mean_returns','stratification'):
        assert blocked[key]==plain[key]
    # A's half remains cash, B's half gains 20%; no reallocation to B.
    assert blocked['group_curves'][-1]['values'][0]==pytest.approx(1.1)
    assert blocked['trade_constraint_events'][0]['symbol']=='A'


def test_limit_down_delays_exit_marks_and_locks_capital():
    from datetime import date,timedelta
    from quantstone_factor.return_labels import open_portfolios
    days=[date(2026,1,5)+timedelta(days=i) for i in range(4)]
    sections={days[0]:[('A',1),('B',2)],days[2]:[('A',1),('B',2)]}
    prices={(s,d):p for s in 'AB' for d,p in zip(days,[100.,90.,80.,85.])}
    result=open_portfolios(sections,days,prices,prices,prices,1,2,'open_vwap',lambda *a:None,
        sell_blocks={('A',days[1]):'跌停',('A',days[2]):'跌停'})
    assert [r['values'][0] for r in result['group_curves']]==pytest.approx([1,.9,.8,.85])
    assert len(result['trade_constraint_events'])==2
    assert result['unliquidated_positions']==0
