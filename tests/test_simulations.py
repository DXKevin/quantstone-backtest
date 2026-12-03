from datetime import datetime
import time
import pytest
from zoneinfo import ZoneInfo

from quantstone_backtest.config import RunConfig
from quantstone_backtest.example import EXAMPLE
from quantstone_backtest.jobs import JobManager
from quantstone_backtest.simulations import SimulationCreate, SimulationManager


SHANGHAI = ZoneInfo("Asia/Shanghai")


def source_run():
    config = RunConfig(
        strategy_id="a" * 32,
        name="基准回测",
        strategy=EXAMPLE,
        source="demo",
        start="2026-11-02",
        end="2026-11-04",
    )
    return {
        "id": "b" * 32,
        "name": "基准回测",
        "strategy_id": "a" * 32,
        "status": "completed",
        "kind": "run",
        "start": "2026-11-02",
        "end": "2026-11-04",
        "config": config.model_dump(mode="json"),
        "result": {
            "equity_curve": [{"date": "2026-11-04", "net_value": "1"}],
            "trades": [],
            "position_history": [],
            "logs": [],
            "account": {"net_value": "1"},
        },
    }


def wait_simulation(manager, identifier):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        value = manager.get(identifier)
        if value["status"] != "running":
            return value
        time.sleep(.05)
    raise AssertionError("simulation worker timed out")


def test_continue_simulation_advances_one_trading_day_without_new_report(tmp_path):
    jobs = JobManager(tmp_path / "runs")
    manager = SimulationManager(
        tmp_path / "simulations", jobs, data_source="demo", scheduler=False,
        clock=lambda: datetime(2026, 11, 30, 19, tzinfo=SHANGHAI),
    )
    try:
        simulation = manager.create(source_run(), SimulationCreate(
            source_run_id="b" * 32, name="接续模拟盘", start_mode="continue",
        ))
        assert simulation["last_completed_date"] == "2026-11-04"
        assert simulation["catchup_active"]
        manager.tick()
        running = manager.get(simulation["id"])
        assert running["status"] == "running"
        completed = wait_simulation(manager, simulation["id"])
        assert completed["status"] == "idle"
        assert completed["last_completed_date"] == "2026-11-05"
        assert completed["result"]["equity_curve"][-1]["date"] == "2026-11-05"
        assert completed["result"]["simulation_schedule"] == {
            "suggested_time": "18:30", "timezone": "Asia/Shanghai",
        }
        assert completed["run_count"] == 1
        assert jobs.list() == []
    finally:
        manager.close()
        jobs.close()


def test_fresh_simulation_starts_empty_on_latest_date(tmp_path):
    jobs = JobManager(tmp_path / "runs")
    manager = SimulationManager(
        tmp_path / "simulations", jobs, data_source="demo", scheduler=False,
        clock=lambda: datetime(2026, 11, 30, 19, tzinfo=SHANGHAI),
    )
    try:
        simulation = manager.create(source_run(), SimulationCreate(
            source_run_id="b" * 32, name="空仓模拟盘", start_mode="fresh",
            fresh_start="2026-11-06", initial_cash="500000", run_mode="auto",
            scheduled_time="18:45",
        ))
        assert simulation["result"] is None
        assert simulation["start_date"] == "2026-11-30"
        manager.tick()
        completed = wait_simulation(manager, simulation["id"])
        assert completed["last_completed_date"] == "2026-11-30"
        assert completed["result"]["equity_curve"][0]["date"] == "2026-11-30"
        assert completed["initial_cash"] == "500000"
    finally:
        manager.close()
        jobs.close()


def test_recent_returns_rebases_and_keeps_missing_benchmark():
    from quantstone_backtest.simulations import recent_returns
    curve = [
        {"date": "2026-11-02", "net_value": "2", "benchmark_net_value": "4"},
        {"date": "2026-11-03", "net_value": "2.2", "benchmark_net_value": "4.2"},
        {"date": "2026-11-04", "net_value": "2.4"},
    ]
    rows = recent_returns(curve, count=2)
    assert abs(rows[0]["strategy"] - .1) < 1e-10
    assert abs(rows[0]["benchmark"] - .05) < 1e-10
    assert rows[-1]["benchmark"] is None
    assert recent_returns([]) == []
    assert recent_returns(curve[:1])[0]["strategy"] == 1


def test_delete_simulation_removes_record(tmp_path):
    jobs = JobManager(tmp_path / "runs")
    manager = SimulationManager(
        tmp_path / "simulations", jobs, data_source="demo", scheduler=False,
        clock=lambda: datetime(2026, 11, 5, 14, tzinfo=SHANGHAI),
    )
    try:
        item = manager.create(source_run(), SimulationCreate(source_run_id="b"*32, name="待删除"))
        manager.cancel(item["id"])
        result = manager.delete(item["id"])
        assert result["deleted"] == item["id"]
        assert not (tmp_path / "simulations" / item["id"]).exists()
        with pytest.raises(KeyError):
            manager.get(item["id"])
    finally:
        manager.close()
        jobs.close()


def test_catchup_skips_weekend_and_preserves_single_report(tmp_path):
    jobs = JobManager(tmp_path / "runs")
    manager = SimulationManager(tmp_path / "simulations", jobs, data_source="demo",
                                scheduler=False, clock=lambda: datetime(2026, 11, 8, 19, tzinfo=SHANGHAI))
    try:
        item = manager.create(source_run(), SimulationCreate(source_run_id="b"*32, name="补跑"))
        manager.catch_up(item["id"])
        for _ in range(3):  # Thursday, Friday, then weekend-only probe.
            manager.tick()
            value = wait_simulation(manager, item["id"])
        assert value["catchup_state"] == "completed"
        assert not value["catchup_active"]
        assert value["last_completed_date"] == "2026-11-06"
        assert value["run_count"] == 2
        assert value["result"]["equity_curve"][-1]["date"] == "2026-11-06"
        assert jobs.list() == []
    finally:
        manager.close()
        jobs.close()


def test_catchup_cancel_pending_and_before_close(tmp_path):
    jobs = JobManager(tmp_path / "runs")
    manager = SimulationManager(tmp_path / "simulations", jobs, data_source="demo",
                                scheduler=False, clock=lambda: datetime(2026, 11, 5, 14, tzinfo=SHANGHAI))
    try:
        item = manager.create(source_run(), SimulationCreate(source_run_id="b"*32, name="补跑"))
        import pytest
        with pytest.raises(RuntimeError, match="当前可运行"):
            manager.catch_up(item["id"])
        manager.clock = lambda: datetime(2026, 11, 6, 19, tzinfo=SHANGHAI)
        manager.catch_up(item["id"])
        value = manager.cancel(item["id"])
        manager.tick()
        assert not value["catchup_active"]
        assert value["catchup_state"] == "cancelled"
        assert manager.get(item["id"])["run_count"] == 0
    finally:
        manager.close()
        jobs.close()


def test_catchup_failure_preserves_last_success_and_stops(tmp_path):
    jobs = JobManager(tmp_path / "runs")
    manager = SimulationManager(tmp_path / "simulations", jobs, data_source="demo",
                                scheduler=False, clock=lambda: datetime(2026, 11, 9, 19, tzinfo=SHANGHAI))
    try:
        source = source_run()
        source["config"]["strategy"] = 'def handle_bar(ctx):\n    raise ValueError("数据尚未更新")'
        item = manager.create(source, SimulationCreate(source_run_id="b"*32, name="失败"))
        manager.catch_up(item["id"])
        manager.tick()
        value = wait_simulation(manager, item["id"])
        assert not value["catchup_active"]
        assert value["status"] == "error"
        assert "数据尚未更新" in value["last_error"]
        assert value["last_completed_date"] == "2026-11-04"
        manager.tick()
        assert manager.get(item["id"])["last_job_id"] == value["last_job_id"]
    finally:
        manager.close()
        jobs.close()


def test_catchup_running_cancel_does_not_restart(tmp_path):
    jobs = JobManager(tmp_path / "runs")
    manager = SimulationManager(tmp_path / "simulations", jobs, data_source="demo",
                                scheduler=False, clock=lambda: datetime(2026, 11, 9, 19, tzinfo=SHANGHAI))
    try:
        source = source_run()
        source["config"]["strategy"] = "def handle_bar(ctx):\n    while True: pass"
        item = manager.create(source, SimulationCreate(source_run_id="b"*32, name="取消"))
        manager.catch_up(item["id"])
        manager.tick()
        job_id = manager.get(item["id"])["last_job_id"]
        value = manager.cancel(item["id"])
        manager.tick()
        assert value["status"] == "idle"
        assert value["catchup_state"] == "cancelled"
        assert jobs.get(job_id)["status"] == "cancelled"
        assert manager.get(item["id"])["last_job_id"] == job_id
        assert value["last_completed_date"] == "2026-11-04"
    finally:
        manager.close()
        jobs.close()


def test_catchup_waits_for_worker_then_resumes(tmp_path, monkeypatch):
    jobs = JobManager(tmp_path / "runs")
    manager = SimulationManager(tmp_path / "simulations", jobs, data_source="demo",
                                scheduler=False, clock=lambda: datetime(2026, 11, 5, 19, tzinfo=SHANGHAI))
    try:
        item = manager.create(source_run(), SimulationCreate(source_run_id="b"*32, name="排队"))
        manager.catch_up(item["id"])
        submit = jobs.submit
        def busy(*args, **kwargs):
            raise RuntimeError("运行中的任务已达上限")
        monkeypatch.setattr(jobs, "submit", busy)
        manager.tick()
        assert manager.get(item["id"])["catchup_active"]
        monkeypatch.setattr(jobs, "submit", submit)
        manager.tick()
        value = wait_simulation(manager, item["id"])
        assert value["catchup_state"] == "completed"
        assert value["run_count"] == 1
    finally:
        manager.close()
        jobs.close()


def test_simulation_missing_target_data_is_not_accepted(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from quantstone_backtest.demand_data import DemandData
    config = RunConfig(strategy=EXAMPLE, source="sdk", start="2026-11-02",
                       end="2026-11-05", simulation_id="a"*32)
    monkeypatch.setattr(DemandData, "_read", lambda self, symbols: SimpleNamespace(bars=[], metadata={}))
    data = DemandData(config)
    data.load("000001.SZ")
    data.status.basic = {"000001.SZ": {"list_date": "1991-04-03"}}
    data.status.suspensions["000001.SZ"] = []
    with pytest.raises(ValueError, match="缺少当日日线"):
        data.validate_day("000001.SZ", config.end)
    data.client = SimpleNamespace(read=lambda *args, **kwargs: SimpleNamespace(
        to_pylist=lambda: [{"trade_date": "2026-11-04", "close": 100}]))
    data.daily_client = data.client
    with pytest.raises(ValueError, match="尚未更新"):
        data.load_benchmark("000300.SH")


def test_simulation_revision_and_list_cache_follow_result_changes(tmp_path, monkeypatch):
    from quantstone_backtest.storage import write_json
    import quantstone_backtest.simulations as module
    jobs = JobManager(tmp_path / "runs")
    manager = SimulationManager(tmp_path / "simulations", jobs, data_source="demo",
                                scheduler=False, clock=lambda: datetime(2026, 11, 4, 19, tzinfo=SHANGHAI))
    try:
        item = manager.create(source_run(), SimulationCreate(source_run_id="b"*32, name="缓存验证"))
        identifier = item["id"]
        before = manager.revision(identifier)
        manager.list()
        original = module.read_json
        reads = []
        def read(path, *args):
            reads.append(path.name)
            return original(path, *args)
        monkeypatch.setattr(module, "read_json", read)
        manager.list()
        assert "result.json" not in reads
        write_json(manager.path(identifier) / "result.json", {"equity_curve": [{"date":"2026-11-04","net_value":"1.1"}]})
        assert manager.revision(identifier) != before
        assert abs(manager.list()[0]["recent_returns"][0]["strategy"]-.1) < 1e-10
        assert "result.json" in reads
    finally:
        manager.close()
        jobs.close()


@pytest.mark.parametrize("frequency", ["1d", "1m"])
def test_checkpoint_resume_matches_full_replay_with_pending_orders(tmp_path, frequency):
    jobs = JobManager(tmp_path / "runs")
    manager = SimulationManager(tmp_path / "simulations", jobs, data_source="demo", scheduler=False,
                                clock=lambda: datetime(2026, 11, 6, 19, tzinfo=SHANGHAI))
    try:
        source = source_run()
        source["config"]["frequency"] = frequency
        source["config"]["strategy"] = """
counter = 0
def init(c):
    c.set_benchmark("000300.SH")
    c.state.days = 0
def after_trading(c):
    global counter
    counter += 1
    c.state.days += 1
    globals()["dynamic"] = globals().get("dynamic", 0) + 1
    c.history("000001.SZ", 6)
    c.log(f"days={c.state.days},global={counter},dynamic={globals().get('dynamic')}")
def handle_bar(c):
    if c.state.days == 3 and not c.orders():
        c.order("000001.SZ", "buy", 100, limit_price=1)
"""
        item = manager.create(source, SimulationCreate(source_run_id="b"*32, name="状态续跑"))
        manager.tick()
        first = wait_simulation(manager, item["id"])
        assert first["result"]["execution"]["mode"] == "replay"
        manager.tick()
        resumed = wait_simulation(manager, item["id"])
        assert resumed["result"]["execution"] == {"mode": "checkpoint", "processed_sessions": 1}
        from quantstone_backtest.worker import run
        from quantstone_backtest.storage import write_json, read_json
        path = tmp_path / "full"
        write_json(path / "config.json", {**source["config"], "end":"2026-11-06"})
        run(path)
        full = read_json(path / "result.json")
        for key in ["account", "trades", "orders", "equity_curve", "position_history", "logs", "metrics"]:
            assert resumed["result"][key] == full[key], key
    finally:
        manager.close()
        jobs.close()


def test_incompatible_checkpoint_falls_back_explicitly(tmp_path):
    from quantstone_backtest.worker import run
    from quantstone_backtest.storage import read_json, write_json
    config = source_run()['config']
    write_json(tmp_path / 'config.json', {**config, 'end':'2026-11-05', 'simulation_next_after':'2026-11-04'})
    (tmp_path / 'resume.pkl').write_bytes(b'corrupt checkpoint')
    run(tmp_path)
    result = read_json(tmp_path / 'result.json')
    assert result['execution']['mode'] == 'replay'
    assert any('检查点恢复不可用' in row['message'] for row in result['warnings'])


def test_checkpoint_mismatch_explains_reason_before_preparing_market_data(tmp_path):
    from datetime import date
    import cloudpickle
    from quantstone_backtest.checkpoints import identity, identity_parts, restore_checkpoint
    from quantstone_backtest.config import RunConfig
    config = RunConfig.model_validate(source_run()['config'])
    path = tmp_path / 'resume.pkl'
    path.write_bytes(cloudpickle.dumps({'identity': identity(config), 'identity_parts': identity_parts(config)}))
    changed = config.model_copy(update={'strategy': 'def init(c): pass'})
    def forbidden():
        raise AssertionError('Prepared data for an incompatible checkpoint')
    with pytest.raises(ValueError, match='配置或策略代码'):
        restore_checkpoint(path, changed, None, None, date(2026, 11, 4), prepare=forbidden)
