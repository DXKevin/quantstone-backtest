import pytest
from fastapi.testclient import TestClient
from quantstone_backtest.api import create_app


@pytest.mark.parametrize('kind', ['strategy', 'factor'])
def test_empty_folder_persists_and_can_be_renamed(tmp_path, kind):
    headers = {'X-Quantstone-Client': 'workbench'}
    endpoint = f'/api/{kind}-folders'
    with TestClient(create_app(tmp_path / 'runs', data_source='demo')) as client:
        assert client.post(endpoint, json={'name': '空目录'}).status_code == 403
        assert client.post(endpoint, headers=headers, json={'name': '   '}).status_code == 422
        assert client.post(endpoint, headers=headers, json={'name': '../x'}).status_code == 422
        assert client.post(endpoint, headers=headers, json={'name': ' 空目录 '}).status_code == 201
        assert '空目录' in client.get(endpoint).json()
        assert client.post(endpoint, headers=headers, json={'name': '空目录'}).status_code in (409, 422)
        response = client.post(endpoint+'/rename', headers=headers,
                               json={'current': '空目录', 'replacement': '新目录'})
        assert response.status_code == 200
        assert response.json()[f'{kind}_count'] == 0
        assert '空目录' not in client.get(endpoint).json()
    with TestClient(create_app(tmp_path / 'runs', data_source='demo')) as client:
        assert '新目录' in client.get(endpoint).json()
        assert '空目录' not in client.get(endpoint).json()
