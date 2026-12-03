from quantstone_backtest.engine import load_strategy
from quantstone_backtest.strategy_modules import modules_fingerprint
import pytest


def test_custom_modules_imported_at_load_and_callback(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    root = tmp_path / 'helpers'
    root.mkdir()
    (root / 'local_strategy_inputs.py').write_text('VALUE = 42\n')
    monkeypatch.setenv('QUANTSTONE_STRATEGY_PATH', str(root))
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.chdir(tmp_path)
    strategy = load_strategy('''
from local_strategy_inputs import VALUE
def handle_bar(context):
    from local_strategy_inputs import VALUE as runtime_value
    context.value = VALUE + runtime_value
''')
    context = SimpleNamespace()
    strategy.handle_bar(context)
    assert context.value == 84
    sys.modules.pop('local_strategy_inputs', None)


def test_helper_edits_invalidate_checkpoint_identity(tmp_path, monkeypatch):
    from quantstone_backtest.checkpoints import identity
    from quantstone_backtest.config import RunConfig
    monkeypatch.setenv('QUANTSTONE_STRATEGY_PATH', str(tmp_path))
    config = RunConfig(strategy='def handle_bar(c): pass', start='2026-11-02', end='2026-11-03')
    before = identity(config)
    helper = tmp_path / 'helper.py'
    helper.write_text('VALUE = 1\n')
    added = identity(config)
    helper.write_text('VALUE = 2\n')
    assert before != added != identity(config)
    fingerprint = modules_fingerprint()
    (tmp_path / 'factors.csv').write_text('ignored data file')
    assert modules_fingerprint() == fingerprint


def test_store_migrates_and_uses_single_editable_source(tmp_path):
    from quantstone_backtest.strategies import StrategyStore, StrategyUpdate
    from quantstone_backtest.storage import write_json, read_json
    identifier = 'a' * 32
    old = {'id': identifier, 'name': 'local', 'code': 'def handle_bar(c): pass',
           'created_at': '2026-01-01', 'updated_at': '2026-01-01', 'status': 'active'}
    write_json(tmp_path / f'{identifier}.json', old)
    store = StrategyStore(tmp_path)
    assert not (tmp_path / f'{identifier}.json').exists()
    assert 'code' not in read_json(tmp_path / identifier / 'strategy.json')
    source = tmp_path / identifier / 'strategy.py'
    source.write_text('def handle_bar(c):\n    c.log("edited")')
    assert store.get(identifier)['code'] == source.read_text()
    store.update(identifier, StrategyUpdate(**{**store.get(identifier), 'name': 'renamed'}))
    assert store.list()[0]['name'] == 'renamed'
    assert len(StrategyStore(tmp_path).list()) == 1


def test_strategy_store_delete_removes_project(tmp_path):
    from quantstone_backtest.strategies import StrategyInput, StrategyStore
    store = StrategyStore(tmp_path)
    item = store.create(StrategyInput(name="删除测试", code="def handle_bar(c):\n    pass\n"))
    assert store.delete(item["id"]) == {"deleted": item["id"]}
    with pytest.raises(KeyError):
        store.get(item["id"])


def test_strategy_directory_takes_part_in_module_resolution(tmp_path, monkeypatch):
    monkeypatch.delenv('QUANTSTONE_STRATEGY_PATH', raising=False)
    monkeypatch.setenv('QUANTSTONE_STRATEGY_DIRECTORY', str(tmp_path))
    from quantstone_backtest.strategy_modules import module_directories
    assert module_directories() == (tmp_path,)


def test_editable_entry_does_not_invalidate_frozen_strategy(tmp_path, monkeypatch):
    from quantstone_backtest.checkpoints import identity
    from quantstone_backtest.config import RunConfig
    monkeypatch.delenv('QUANTSTONE_STRATEGY_PATH', raising=False)
    monkeypatch.setenv('QUANTSTONE_STRATEGY_DIRECTORY', str(tmp_path))
    config = RunConfig(strategy='def handle_bar(c): pass', start='2026-11-02', end='2026-11-03')
    (tmp_path / 'strategy.py').write_text(config.strategy)
    before = identity(config)
    (tmp_path / 'strategy.py').write_text('def handle_bar(c): c.log("editor draft")')
    assert identity(config) == before
    assert identity(config.model_copy(update={'end': '2026-11-04'})) == before
    assert identity(config.model_copy(update={'strategy': 'def init(c): pass'})) != before
