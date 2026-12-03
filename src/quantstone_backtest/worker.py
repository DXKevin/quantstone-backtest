"""One trusted strategy per disposable process; never run inside the web server."""
import argparse
import contextlib
from datetime import timedelta, datetime, time as daytime
import os
import pickle
import time
import traceback
from pathlib import Path

from .live_store import LiveWriter
from .config import RunConfig
from .checkpoints import save_checkpoint, restore_checkpoint
from .data import CALENDAR, as_date
from .demand_data import DemandData
from .engine import Engine, load_strategy
from .models import FeeModel, SHANGHAI
from .storage import read_json, write_json


class BoundedOutput:
    def __init__(self, stream, limit=1_000_000):
        self.stream, self.remaining = stream, limit

    def write(self, text):
        text = str(text)
        if self.remaining > 0:
            part = text[:self.remaining]
            self.stream.write(part)
            self.stream.flush()
            self.remaining -= len(part)
        return len(text)

    def flush(self):
        self.stream.flush()


def run(directory: Path):
    preparation_started = time.monotonic()
    replay_started = None
    config = RunConfig.model_validate(read_json(directory / "config.json"))
    modules = read_json(directory / "strategy_modules.json")
    if modules:
        os.environ["QUANTSTONE_STRATEGY_DIRECTORY"] = modules["directory"]
    elif config.strategy_id:
        os.environ["QUANTSTONE_STRATEGY_DIRECTORY"] = str(directory.parent.parent / "strategies" / config.strategy_id)
    warning_entries = []
    def warning_sink(message, stamp):
        if not isinstance(stamp, datetime):
            stamp = datetime.combine(stamp, daytime(9), SHANGHAI)
        entry = {"time": stamp.isoformat(), "message": str(message)[:4000]}
        warning_entries.append(entry)
        with (directory / "warning.log").open("a", encoding="utf-8") as stream:
            stream.write(f"{stamp.strftime('%Y-%m-%d %H:%M:%S')}  {entry['message']}\n")
    live = LiveWriter(directory)
    engine = None
    preview_curve = []
    trading_dates = []
    last_preview_write = 0.0
    last_stage = None
    def progress(value):
        nonlocal last_preview_write, last_stage
        if engine is not None:
            live.flush(engine)
        value = dict(value)
        point = value.pop("equity_point", None)
        if point:
            preview_curve.append(point)
        current = time.monotonic()
        value["preparation_seconds"] = (replay_started or current) - preparation_started
        value["replay_seconds"] = current - replay_started if replay_started else 0
        if (current - last_preview_write >= .1 or value.get("stage") != last_stage
                or value.get("completed") == value.get("total")):
            if trading_dates:
                write_json(directory / "preview.json", {"equity_curve": preview_curve, "trading_dates": trading_dates})
            write_json(directory / "progress.json", value)
            last_preview_write = current
            last_stage = value.get("stage")
    progress({"stage": "loading", "completed": 0, "total": 1})
    client = None
    if config.source == "sdk":
        try:
            from quantstone_sdk import QuantStoneClient
        except ImportError as exc:
            raise RuntimeError("请安装 quantstone-data/sdk/python 后使用真实数据") from exc
        client = QuantStoneClient(os.environ.get("QUANTSTONE_API_URL", "http://127.0.0.1:5173/api/v1"), timeout=120)
    next_after = config.simulation_next_after
    if config.simulation_next_after is not None:
        first = config.simulation_next_after + timedelta(days=1)
        if client is None:
            days = [first + timedelta(days=i) for i in range((config.end - first).days + 1)]
            next_sessions = [day for day in days if day.weekday() < 5]
        else:
            calendar = client.read(CALENDAR, exchange="SSE").to_pylist()
            if not calendar or max(as_date(row["cal_date"]) for row in calendar) < config.end:
                raise RuntimeError("交易日历尚未覆盖补跑截止日期")
            next_sessions = [as_date(row["cal_date"]) for row in calendar
                             if row["is_open"] == 1 and first <= as_date(row["cal_date"]) <= config.end]
        if not next_sessions:
            write_json(directory / "result.json", {"simulation_no_session": True})
            return
        config = config.model_copy(update={"end": min(next_sessions), "simulation_next_after": None})
    progress_callback = lambda p: progress({"stage": "running", **p})
    engine = None
    checkpoint_note = ""
    if next_after is not None and (directory / "resume.pkl").exists():
        incremental = config.model_copy(update={"start": next_after + timedelta(days=1) if config.source == "sdk" else config.start})
        data = DemandData(incremental, client, warning_sink)
        try:
            engine = restore_checkpoint(directory / "resume.pkl", config, data, progress_callback, next_after,
                                        prepare=lambda: data.prepare(progress, history_start=config.start))
        except (EOFError, OSError, TypeError, AttributeError, ImportError, ValueError, pickle.UnpicklingError) as exc:
            checkpoint_note = f"检查点恢复不可用，完整重放：{exc}"
    if next_after is not None and (directory / "resume.pkl").exists() and engine is None and not checkpoint_note:
        checkpoint_note = "检查点版本或区间不匹配，使用完整重放"
    resumed = engine is not None
    if engine is None:
        data = DemandData(config, client, warning_sink)
        data.prepare(progress)
        initial_bars = [bar for symbol in config.symbols for bar in data.load(symbol)]
        strategy = load_strategy(config.strategy)
        fees = FeeModel(config.commission_rate, config.minimum_commission, config.sell_tax_rate, config.transfer_rate)
        engine = Engine(initial_bars, strategy, initial_cash=config.initial_cash, fees=fees,
                        frequency=config.frequency, sessions=data.bundle.sessions, start=config.start, end=config.end,
                        symbols=config.symbols, data_loader=data.load,
                        benchmark_loader=data.load_benchmark, progress=progress_callback)
    else:
        preview_curve.extend(engine.curve)
    warning_entries[:0] = engine.warnings
    engine.warnings = warning_entries
    engine.warning_sink = warning_sink
    resolver = data.security_name_resolver()
    live.resolver = lambda: resolver
    engine.live_update = lambda: live.flush(engine)
    trading_dates = sorted({point["date"] for point in preview_curve} |
                           {day.isoformat() for day in engine.sessions})
    write_json(directory / "preview.json", {"equity_curve": preview_curve, "trading_dates": trading_dates})
    if checkpoint_note:
        engine.context.warn(checkpoint_note)
    def checkpoint(engine):
        try:
            save_checkpoint(directory / "checkpoint.pkl", engine, config)
        except Exception as exc:
            # Unsupported user objects must never prevent a valid backtest result.
            engine.context.warn(f"策略状态无法保存，下次使用完整重放：{exc}")
    replay_started = time.monotonic()
    progress({"stage": "running", "completed": 0, "total": len(engine.sessions)})
    live.start(engine)
    try:
        result = engine.run(resume=resumed, checkpoint=checkpoint)
    finally:
        live.close(engine)
    timing = {"preparation_seconds": replay_started - preparation_started,
              "replay_seconds": time.monotonic() - replay_started}
    result["timing"] = timing
    progress({"stage": "finished", "completed": len(engine.sessions), "total": len(engine.sessions)})
    bundle = data.bundle
    result["execution"] = {"mode": "checkpoint" if resumed else "replay",
                           "processed_sessions": len(engine.sessions)}
    data.security_name_resolver(result["loaded_symbols"]).enrich(result, config.end)
    result["data"] = bundle.metadata
    result["configuration"] = config.model_dump(mode="json", exclude={"strategy"})
    write_json(directory / "result.json", result)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    with (args.directory / "console.log").open("w", encoding="utf-8") as log, \
            (args.directory / "error.log").open("w", encoding="utf-8") as error_log:
        with contextlib.redirect_stdout(BoundedOutput(log)), contextlib.redirect_stderr(BoundedOutput(error_log)):
            try:
                run(args.directory)
            except BaseException:
                write_json(args.directory / "error.json", {"error": traceback.format_exc(limit=15)[-16000:]})
                raise SystemExit(1)


if __name__ == "__main__":
    main()
