from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import isfinite
from pathlib import Path
import threading
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

from .config import RunConfig
from .models import SHANGHAI
from .storage import read_json, write_json


def shanghai_now() -> datetime:
    return datetime.now(SHANGHAI)


def timestamp() -> str:
    return shanghai_now().isoformat()


class SimulationCreate(BaseModel):
    source_run_id: str = Field(min_length=32, max_length=32)
    name: str = Field(min_length=1, max_length=100)
    start_mode: Literal["continue", "fresh"] = "continue"
    run_mode: Literal["manual", "auto"] = "manual"
    scheduled_time: str = "18:30"
    fresh_start: date | None = None
    initial_cash: Decimal | None = Field(default=None, gt=0, le=Decimal("1000000000000"))

    @field_validator("source_run_id")
    @classmethod
    def valid_identifier(cls, value):
        if any(character not in "0123456789abcdef" for character in value):
            raise ValueError("回测标识必须是 32 位小写十六进制")
        return value

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("模拟盘名称不能为空")
        return value

    @field_validator("scheduled_time")
    @classmethod
    def valid_time(cls, value):
        try:
            parsed = time.fromisoformat(value)
        except ValueError:
            raise ValueError("自动运行时间必须使用 HH:MM") from None
        if parsed.second or parsed.microsecond:
            raise ValueError("自动运行时间精确到分钟")
        return parsed.strftime("%H:%M")

    @model_validator(mode="after")
    def fresh_fields(self):
        if self.start_mode == "fresh" and (self.fresh_start is None or self.initial_cash is None):
            raise ValueError("空仓启动需要开始日期和初始资金")
        return self


class SimulationUpdate(BaseModel):
    run_mode: Literal["manual", "auto"]
    scheduled_time: str

    _time = field_validator("scheduled_time")(SimulationCreate.valid_time.__func__)


class SimulationManager:
    """Persistent simulation accounts advanced by hidden one-day replay jobs."""

    def __init__(self, root: Path, jobs, *, data_source: str, scheduler=True, clock=shanghai_now):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.jobs, self.data_source, self.clock = jobs, data_source, clock
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        if scheduler:
            self.thread = threading.Thread(target=self._schedule_loop, daemon=True)
            self.thread.start()

    def path(self, identifier: str) -> Path:
        if len(identifier) != 32 or any(character not in "0123456789abcdef" for character in identifier):
            raise KeyError(identifier)
        path = self.root / identifier
        if not (path / "simulation.json").is_file():
            raise KeyError(identifier)
        return path

    def _read(self, identifier: str) -> dict:
        return read_json(self.path(identifier) / "simulation.json")

    def _write(self, value: dict) -> None:
        write_json(self.root / value["id"] / "simulation.json", value)

    def create(self, source_run: dict, value: SimulationCreate) -> dict:
        if source_run.get("status") != "completed" or not source_run.get("result"):
            raise ValueError("只能基于已完成的正式回测创建模拟盘")
        source_config = RunConfig.model_validate(source_run.get("config") or {})
        identifier, now = uuid4().hex, timestamp()
        fresh_start = value.fresh_start
        if fresh_start and fresh_start > self.clock().date():
            raise ValueError("空仓启动日期不能晚于今天")
        initial_cash = value.initial_cash if value.start_mode == "fresh" else source_config.initial_cash
        start_date = fresh_start if value.start_mode == "fresh" else source_config.start
        config = source_config.model_copy(update={
            "name": value.name,
            "source": self.data_source,
            "start": start_date,
            "end": start_date,
            "initial_cash": initial_cash,
            "simulation_id": identifier,
        })
        record = {
            "id": identifier, "name": value.name, "source_run_id": source_run["id"],
            "strategy_id": source_run.get("strategy_id"), "strategy_name": source_run.get("name", ""),
            "start_mode": value.start_mode, "run_mode": value.run_mode,
            "scheduled_time": value.scheduled_time, "timezone": "Asia/Shanghai",
            "start_date": str(start_date), "source_end": source_run.get("end"),
            "initial_cash": str(initial_cash),
            "last_completed_date": source_run.get("end") if value.start_mode == "continue" else None,
            "status": "idle", "run_count": 0, "last_job_id": None,
            "last_error": None, "created_at": now, "updated_at": now,
        }
        directory = self.root / identifier
        directory.mkdir()
        write_json(directory / "config.json", config.model_dump(mode="json"))
        if value.start_mode == "continue":
            write_json(directory / "result.json", source_run["result"])
        write_json(directory / "executions.json", [])
        self._write(record)
        return self.get(identifier)

    def _reconcile(self, record: dict) -> dict:
        if record.get("status") != "running" or not record.get("last_job_id"):
            return record
        job = self.jobs.get(record["last_job_id"])
        if job["status"] == "running":
            return record
        executions_path = self.path(record["id"]) / "executions.json"
        executions = read_json(executions_path, [])
        if any(item.get("job_id") == job["id"] for item in executions):
            return record
        execution = {
            "job_id": job["id"], "status": job["status"], "started_at": job.get("created_at"),
            "finished_at": job.get("finished_at"), "error": job.get("error"),
        }
        if job["status"] == "completed":
            curve = job["result"].get("equity_curve") or []
            if not curve:
                execution["status"] = "failed"
                execution["error"] = "增量运行没有生成交易日结果"
                record.update(status="error", last_error=execution["error"])
            else:
                completed_date = curve[-1]["date"]
                execution["trade_date"] = completed_date
                write_json(self.path(record["id"]) / "result.json", job["result"])
                record.update(
                    status="idle", last_completed_date=completed_date, last_error=None,
                    run_count=record.get("run_count", 0) + 1, last_auto_attempt_at=None,
                )
        else:
            record.update(status="error", last_error=job.get("error") or "模拟盘运行失败")
        executions.append(execution)
        write_json(executions_path, executions)
        record["updated_at"] = timestamp()
        self._write(record)
        return record

    def get(self, identifier: str, detail=True) -> dict:
        with self.lock:
            record = self._reconcile(self._read(identifier))
            value = dict(record)
            if detail:
                value["config"] = read_json(self.path(identifier) / "config.json")
                value["result"] = read_json(self.path(identifier) / "result.json")
                value["executions"] = list(reversed(read_json(self.path(identifier) / "executions.json", [])))
                if record.get("last_job_id"):
                    value["job"] = self.jobs.get(record["last_job_id"])
            else:
                result = read_json(self.path(identifier) / "result.json", {}) or {}
                value["recent_returns"] = recent_returns(result.get("equity_curve") or [])
            return value

    def list(self) -> list[dict]:
        with self.lock:
            values = [self.get(path.name, detail=False) for path in self.root.iterdir() if path.is_dir()]
        return sorted(values, key=lambda item: item["updated_at"], reverse=True)

    def update(self, identifier: str, value: SimulationUpdate) -> dict:
        with self.lock:
            record = self._reconcile(self._read(identifier))
            record.update(**value.model_dump(), updated_at=timestamp())
            self._write(record)
            return self.get(identifier)

    def advance(self, identifier: str, *, automatic=False) -> dict:
        with self.lock:
            record = self._reconcile(self._read(identifier))
            if record["status"] == "running":
                raise RuntimeError("模拟盘正在运行")
            today = self.clock().date()
            if record.get("last_completed_date"):
                next_after = date.fromisoformat(record["last_completed_date"])
            else:
                next_after = date.fromisoformat(record["start_date"]) - timedelta(days=1)
            if next_after >= today:
                raise RuntimeError("尚无新的交易日可以运行")
            probe_end = min(today, next_after + timedelta(days=31))
            base = read_json(self.path(identifier) / "config.json")
            config = RunConfig.model_validate({
                **base, "source": self.data_source, "end": probe_end,
                "simulation_next_after": next_after, "simulation_id": identifier,
            })
            job = self.jobs.submit(config, kind="simulation")
            record.update(
                status="running", last_job_id=job["id"], last_error=None,
                updated_at=timestamp(),
            )
            if automatic:
                record["last_auto_attempt_at"] = self.clock().isoformat()
            self._write(record)
            return self.get(identifier)

    def cancel(self, identifier: str) -> dict:
        with self.lock:
            record = self._read(identifier)
            if record.get("last_job_id"):
                self.jobs.cancel(record["last_job_id"])
            return self.get(identifier)

    def _schedule_loop(self):
        while not self.stop_event.wait(10):
            try:
                now = self.clock()
                for record in self.list():
                    if record["run_mode"] != "auto" or record["status"] == "running":
                        continue
                    if now.time() < time.fromisoformat(record["scheduled_time"]):
                        continue
                    attempted = record.get("last_auto_attempt_at")
                    if attempted and now - datetime.fromisoformat(attempted) < timedelta(minutes=15):
                        continue
                    try:
                        self.advance(record["id"], automatic=True)
                    except RuntimeError:
                        record = self._read(record["id"])
                        record["last_auto_attempt_at"] = now.isoformat()
                        self._write(record)
            except Exception:
                # Scheduler failures must not stop the API; the next cycle retries.
                continue

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)


def recent_returns(curve: list[dict], count: int = 30) -> list[dict]:
    """Rebase both series to the close before the visible window, or inception."""
    offset = max(0, len(curve) - count)
    previous = curve[offset - 1] if offset else {}
    def number(value):
        try:
            parsed = float(value)
            return parsed if isfinite(parsed) and parsed > 0 else None
        except (TypeError, ValueError):
            return None
    bases = {key: number(previous.get(key) if offset else 1) for key in ("net_value", "benchmark_net_value")}
    rows = []
    for point in curve[offset:]:
        row = {"date": point["date"]}
        for key, label in (("net_value", "strategy"), ("benchmark_net_value", "benchmark")):
            value = number(point.get(key))
            row[label] = value / bases[key] - 1 if value is not None and bases[key] else None
        rows.append(row)
    return rows
