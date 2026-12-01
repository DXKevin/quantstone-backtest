import json
import sys
import time

import pytest
from fastapi.testclient import TestClient

from quantstone_backtest.api import create_app
from quantstone_factor.models import FactorInput, RunInput
from quantstone_factor.research import Research
from quantstone_factor.storage import read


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
        factor = client.post('/api/factors', headers=headers, json={'name':'fixture', 'code':CODE}).json()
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
        assert client.get(f"/api/factor-runs/{run['id']}/download").content[:4] == b'PAR1'
        assert len(client.get(f"/api/factors/{factor['id']}/runs").json()) == 1
        assert client.get('/api/runs').json() == []
        snapshot = read(tmp_path / 'factor-runs' / run['id'] / 'config.json')
        assert snapshot['code'] == CODE
        assert snapshot['hashes']['factor.py']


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
