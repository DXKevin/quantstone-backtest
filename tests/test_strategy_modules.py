from quantstone_backtest.engine import load_strategy
from quantstone_backtest.strategy_modules import modules_fingerprint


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
