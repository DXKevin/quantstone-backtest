from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import isfinite
from pathlib import Path
import threading
import shutil
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

from .config import RunConfig
from .models import SHANGHAI
from .storage import read_json, write_json, file_revision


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
        if self.start_mode == "fresh" and self.initial_cash is None:
            raise ValueError("空仓启动需要初始资金")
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
        self.recent_cache = {}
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
        fresh_start = self.latest_session() if value.start_mode == "fresh" else None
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
        if value.start_mode == "continue":
            try:
                checkpoint = self.jobs.path(source_run["id"]) / "checkpoint.pkl"
                if checkpoint.exists():
                    shutil.copyfile(checkpoint, directory / "checkpoint.pkl")
            except KeyError:
                pass
        write_json(directory / "executions.json", [])
        self._write(record)
        try:
            return self.catch_up(identifier)
        except RuntimeError:
            return self.get(identifier)

    def latest_session(self) -> date:
        now = self.clock()
        cutoff = now.date() if now.time() >= time(15) else now.date() - timedelta(days=1)
        if self.data_source == "demo":
            while cutoff.weekday() >= 5:
                cutoff -= timedelta(days=1)
            return cutoff
        import os
        from quantstone_sdk import QuantStoneClient
        from .data import CALENDAR, as_date
        client = QuantStoneClient(os.environ.get("QUANTSTONE_API_URL", "http://127.0.0.1:5173/api/v1"), timeout=120)
        calendar = client.read(CALENDAR, exchange="SSE").to_pylist()
        days = [as_date(row["cal_date"]) for row in calendar if row["is_open"] == 1 and as_date(row["cal_date"]) <= cutoff]
        if not days or max(as_date(row["cal_date"]) for row in calendar) < cutoff:
            raise ValueError("交易日历尚未覆盖当前日期")
        return max(days)

    def _reconcile(self, record: dict) -> dict:
        if record.get("status") != "running" or not record.get("last_job_id"):
            return record
        job = self.jobs.get(record["last_job_id"], detail=False)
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
            job = self.jobs.get(record["last_job_id"])
            curve = job["result"].get("equity_curve") or []
            if job["result"].get("simulation_no_session"):
                record.update(status="idle", last_error=None,
                              catchup_state="completed" if record.get("catchup_active") else None,
                              catchup_active=False)
            elif not curve:
                execution["status"] = "failed"
                execution["error"] = "增量运行没有生成交易日结果"
                record.update(status="error", last_error=execution["error"])
            else:
                checkpoint = self.jobs.path(job["id"]) / "checkpoint.pkl"
                if checkpoint.exists():
                    temporary = self.path(record["id"]) / ".checkpoint.tmp"
                    shutil.copyfile(checkpoint, temporary)
                    temporary.replace(self.path(record["id"]) / "checkpoint.pkl")
                else:
                    (self.path(record["id"]) / "checkpoint.pkl").unlink(missing_ok=True)
                completed_date = curve[-1]["date"]
                execution["trade_date"] = completed_date
                write_json(self.path(record["id"]) / "result.json", job["result"])
                record.update(
                    status="idle", last_completed_date=completed_date, last_error=None,
                    run_count=record.get("run_count", 0) + 1, last_auto_attempt_at=None,
                )
        else:
            record.update(status="error", last_error=job.get("error") or "模拟盘运行失败")
        if record["status"] == "error":
            record.update(catchup_active=False, catchup_state="stopped", last_auto_attempt_at=self.clock().isoformat())
        elif record.get("catchup_active") and record.get("last_completed_date", "") >= record["catchup_target"]:
            record.update(catchup_active=False, catchup_state="completed")
        executions.append(execution)
        write_json(executions_path, executions)
        record["updated_at"] = timestamp()
        self._write(record)
        return record

    def revision(self, identifier):
        with self.lock:
            record = self._reconcile(self._read(identifier))
            directory = self.path(identifier)
            token = file_revision(directory / name for name in (
                "simulation.json", "config.json", "result.json", "executions.json",
            ))
            if record.get("last_job_id"):
                token = token[:-1] + self.jobs.revision(record["last_job_id"])[1:]
            return token

    def get(self, identifier: str, detail=True, *, summary=False) -> dict:
        with self.lock:
            record = self._reconcile(self._read(identifier))
            value = dict(record)
            if detail:
                value["config"] = read_json(self.path(identifier) / "config.json")
                if summary and (self.path(identifier) / "result.json").exists():
                    from .report_store import summary as report_summary
                    value["result"] = report_summary(self.path(identifier))
                else:
                    value["result"] = read_json(self.path(identifier) / "result.json")
                value["executions"] = list(reversed(read_json(self.path(identifier) / "executions.json", [])))
                if record.get("last_job_id"):
                    value["job"] = self.jobs.get(record["last_job_id"], include_result=False)
            else:
                result_path = self.path(identifier) / "result.json"
                revision = file_revision([result_path])
                cached = self.recent_cache.get(identifier)
                if cached is None or cached[0] != revision:
                    result = read_json(result_path, {}) or {}
                    cached = (revision, recent_returns(result.get("equity_curve") or []))
                    self.recent_cache[identifier] = cached
                value["recent_returns"] = [dict(point) for point in cached[1]]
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

    def delete(self, identifier: str) -> dict:
        with self.lock:
            record = self._reconcile(self._read(identifier))
            if record["status"] == "running" or record.get("catchup_active"):
                raise RuntimeError("模拟盘正在运行，请先取消后再删除")
            related_jobs = []
            for path in self.jobs.root.glob("*/job.json"):
                job = read_json(path)
                if job.get("simulation_id") == identifier:
                    if job["status"] == "running" or job["id"] in self.jobs.active:
                        raise RuntimeError("模拟盘正在运行，请先取消后再删除")
                    related_jobs.append(job["id"])
            for job_id in related_jobs:
                self.jobs.delete(job_id)
            shutil.rmtree(self.path(identifier))
            self.recent_cache.pop(identifier, None)
            return {"deleted": identifier, "deleted_jobs": len(related_jobs)}

    def advance(self, identifier: str, *, automatic=False, catchup=False) -> dict:
        with self.lock:
            record = self._reconcile(self._read(identifier))
            if record["status"] == "running" or (record.get("catchup_active") and not catchup):
                raise RuntimeError("模拟盘正在运行")
            now = self.clock()
            today = now.date() if now.time() >= time(15) else now.date() - timedelta(days=1)
            if catchup:
                today = min(today, date.fromisoformat(record["catchup_target"]))
            if record.get("last_completed_date"):
                next_after = date.fromisoformat(record["last_completed_date"])
            else:
                next_after = date.fromisoformat(record["start_date"]) - timedelta(days=1)
            if next_after >= today:
                raise RuntimeError("尚无新的交易日可以运行")
            probe_end = today
            base = read_json(self.path(identifier) / "config.json")
            config = RunConfig.model_validate({
                **base, "source": self.data_source, "end": probe_end,
                "simulation_next_after": next_after, "simulation_id": identifier,
            })
            job = self.jobs.submit(config, kind="simulation", checkpoint=self.path(identifier) / "checkpoint.pkl")
            record.update(
                status="running", last_job_id=job["id"], last_error=None,
                updated_at=timestamp(),
            )
            if not catchup:
                record["catchup_state"] = None
            if automatic:
                record["last_auto_attempt_at"] = self.clock().isoformat()
            self._write(record)
            return self.get(identifier)

    def catch_up(self, identifier: str) -> dict:
        with self.lock:
            record = self._reconcile(self._read(identifier))
            if record.get("catchup_active"):
                return self.get(identifier)
            if record["status"] == "running":
                raise RuntimeError("模拟盘正在运行")
            now = self.clock()
            target = now.date() if now.time() >= time(15) else now.date() - timedelta(days=1)
            cursor = record.get("last_completed_date") or str(date.fromisoformat(record["start_date"]) - timedelta(days=1))
            if cursor >= str(target):
                raise RuntimeError("已推进至当前可运行日期")
            record.update(catchup_active=True, catchup_state="running", catchup_target=str(target),
                          catchup_start_count=record.get("run_count", 0), last_error=None,
                          updated_at=timestamp())
            self._write(record)
            # The scheduler submits one job at a time, also when the worker pool is busy.
            return self.get(identifier)

    def cancel(self, identifier: str) -> dict:
        with self.lock:
            record = self._reconcile(self._read(identifier))
            record.update(catchup_active=False, catchup_state="cancelled",
                          last_auto_attempt_at=self.clock().isoformat(), updated_at=timestamp())
            self._write(record)
            if record["status"] == "running" and record.get("last_job_id"):
                self.jobs.cancel(record["last_job_id"])
            self.get(identifier)
            record = self._read(identifier)
            record.update(status="idle", last_error=None, catchup_state="cancelled")
            self._write(record)
            return self.get(identifier)

    def tick(self):
        with self.lock:
            now = self.clock()
            for item in self.root.iterdir():
                if not item.is_dir() or not (item / "simulation.json").is_file():
                    continue
                record = self._reconcile(self._read(item.name))
                if record["status"] == "running":
                    continue
                if record.get("catchup_active"):
                    try:
                        self.advance(record["id"], catchup=True)
                    except RuntimeError:
                        # A full worker pool is temporary; retain the pending request.
                        continue
                    continue
                if record["run_mode"] != "auto" or now.time() < time.fromisoformat(record["scheduled_time"]):
                    continue
                attempted = record.get("last_auto_attempt_at")
                if attempted and now - datetime.fromisoformat(attempted) < timedelta(minutes=15):
                    continue
                try:
                    self.catch_up(record["id"])
                except RuntimeError:
                    pass
                record = self._read(record["id"])
                record["last_auto_attempt_at"] = now.isoformat()
                self._write(record)

    def _schedule_loop(self):
        while not self.stop_event.wait(1):
            try:
                self.tick()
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
