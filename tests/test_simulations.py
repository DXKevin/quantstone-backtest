from datetime import datetime
import time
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
        running = manager.advance(simulation["id"])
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


def test_fresh_simulation_starts_empty_period_on_selected_date(tmp_path):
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
        completed = wait_simulation(manager, manager.advance(simulation["id"])["id"])
        assert completed["last_completed_date"] == "2026-11-06"
        assert completed["result"]["equity_curve"][0]["date"] == "2026-11-06"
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
