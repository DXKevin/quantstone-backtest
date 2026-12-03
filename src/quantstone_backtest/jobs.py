from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import sys
import threading
import shutil
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .storage import read_json, write_json, file_revision, read_tail


def now():
    return datetime.now(timezone.utc).isoformat()


class JobManager:
    def __init__(self, root: Path, max_workers=2, timeout=600, strategy_root=None):
        self.root = root.resolve()
        self.strategy_root = Path(strategy_root or self.root.parent / "strategies").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_workers, self.timeout = max_workers, timeout
        self.lock = threading.RLock()
        self.active = {}
        self.closed = False
        self.file_lock = (self.root / ".server.lock").open("a")
        try:
            fcntl.flock(self.file_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            self.file_lock.close()
            raise RuntimeError("此任务目录已由另一个服务使用；仅支持一个 API worker") from exc
        self.index = {}
        for path in self.root.glob("*/job.json"):
            job = read_json(path)
            if job.get("kind") == "preview":
                shutil.rmtree(path.parent, ignore_errors=True)
                continue
            if job["status"] == "running":
                job.update(status="interrupted", finished_at=now(), error="服务重启，旧任务结果不作为完成结果")
                write_json(path, job)
            self._remember(job)

    def _remember(self, job):
        if job.get("kind", "run") == "run":
            self.index[job["id"]] = dict(job)

    def path(self, identifier):
        if len(identifier) != 32 or any(c not in "0123456789abcdef" for c in identifier):
            raise KeyError(identifier)
        path = self.root / identifier
        if not (path / "job.json").is_file():
            raise KeyError(identifier)
        return path

    def submit(self, config, *, kind="run", checkpoint=None):
        if kind not in {"run", "preview", "simulation"}:
            raise ValueError("未知任务类型")
        with self.lock:
            if self.closed or len(self.active) >= self.max_workers:
                raise RuntimeError("运行中的任务已达上限，请等待或取消任务")
            identifier = uuid4().hex
            path = self.root / identifier
            path.mkdir()
            write_json(path / "config.json", config.model_dump(mode="json"))
            if config.strategy_id:
                write_json(path / "strategy_modules.json", {"directory": str(self.strategy_root / config.strategy_id)})
            if checkpoint is not None and checkpoint.is_file():
                shutil.copyfile(checkpoint, path / "resume.pkl")
            (path / "strategy.py").write_text(config.strategy, encoding="utf-8")
            job = {"id": identifier, "name": config.name, "status": "running", "created_at": now(),
                   "kind": kind,
                   "strategy_id": config.strategy_id,
                   "simulation_id": config.simulation_id,
                   "instrument_type": config.instrument_type, "market": config.market,
                   "source": config.source, "frequency": config.frequency,
                   "start": str(config.start), "end": str(config.end)}
            write_json(path / "job.json", job)
            self._remember(job)
            try:
                process = subprocess.Popen([sys.executable, "-m", "quantstone_backtest.worker", str(path)],
                                           cwd=path, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL, start_new_session=True)
            except OSError as exc:
                job.update(status="failed", error=str(exc), finished_at=now())
                write_json(path / "job.json", job)
                self._remember(job)
                raise
            self.active[identifier] = process
            threading.Thread(target=self._watch, args=(identifier, process), daemon=True).start()
            return job

    @staticmethod
    def _stop(process):
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=2)
            except ProcessLookupError:
                pass

    def _watch(self, identifier, process):
        expired = False
        try:
            process.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            expired = True
            self._stop(process)
        with self.lock:
            path = self.root / identifier
            job = read_json(path / "job.json")
            if job["status"] == "running":
                success = process.returncode == 0 and (path / "result.json").is_file()
                job.update(status="completed" if success and not expired else "failed", finished_at=now())
                if expired:
                    job["error"] = f"超过 {self.timeout} 秒运行时限"
                elif not success:
                    job["error"] = read_json(path / "error.json", {}).get("error", "回测进程异常退出")
                write_json(path / "job.json", job)
                self._remember(job)
            self.active.pop(identifier, None)

    def cancel(self, identifier):
        with self.lock:
            path = self.path(identifier)
            job = read_json(path / "job.json")
            if job["status"] != "running":
                return job
            process = self.active.get(identifier)
            job.update(status="cancelled", finished_at=now())
            write_json(path / "job.json", job)
            self._remember(job)
            if process:
                self._stop(process)
            return job

    def delete(self, identifier):
        with self.lock:
            path = self.path(identifier)
            job = read_json(path / "job.json")
            if job["status"] == "running" or identifier in self.active:
                raise RuntimeError("任务正在运行，请先取消后再删除")
            shutil.rmtree(path)
            self.index.pop(identifier, None)
            return {"deleted": identifier}

    def revision(self, identifier):
        path = self.path(identifier)
        return file_revision(path / name for name in (
            "job.json", "config.json", "progress.json", "result.json",
            "preview.json", "console.log", "error.log", "warning.log", "live.sqlite",
        ))

    def get(self, identifier, detail=True, *, include_result=True, summary=False):
        path = self.path(identifier)
        job = read_json(path / "job.json")
        job.setdefault("instrument_type", "stock")
        job.setdefault("market", "A股")
        job["progress"] = read_json(path / "progress.json", {})
        if detail:
            if job.get("created_at") and (job.get("finished_at") or job["status"] == "running"):
                started = datetime.fromisoformat(job["created_at"])
                finished = datetime.fromisoformat(job["finished_at"]) if job.get("finished_at") else datetime.now(timezone.utc)
                if started.tzinfo is None:
                    started = started.replace(tzinfo=timezone.utc)
                if finished.tzinfo is None:
                    finished = finished.replace(tzinfo=timezone.utc)
                job["elapsed_seconds"] = max(0, (finished - started).total_seconds())
            job["config"] = read_json(path / "config.json")
            if include_result and job["status"] == "completed":
                if summary:
                    from .report_store import summary as report_summary
                    job["result"] = report_summary(path)
                else:
                    job["result"] = read_json(path / "result.json")
            preview = read_json(path / "preview.json") if include_result and job["status"] != "completed" else None
            if preview and job["status"] != "completed":
                job["preview"] = preview
            console = path / "console.log"
            job["console"] = read_tail(console)
            error_console = path / "error.log"
            job["error_console"] = read_tail(error_console)
            job["warning_console"] = read_tail(path / "warning.log")
            if job["status"] != "completed" and (path / "live.sqlite").exists():
                from .live_store import daily_trade_totals, recent_logs
                job["live_details"] = True
                job["live_logs"] = recent_logs(path)
                job["live_trade_totals"] = daily_trade_totals(path)
        return job

    def list(self):
        with self.lock:
            rows = [dict(value) for value in self.index.values() if value.get("kind", "run") == "run"]
        for row in rows:
            if row["status"] == "running":
                row["progress"] = read_json(self.root / row["id"] / "progress.json", {})
        return sorted(rows, key=lambda row: row["created_at"], reverse=True)

    def close(self):
        with self.lock:
            self.closed = True
            for identifier in list(self.active):
                self.cancel(identifier)
            fcntl.flock(self.file_lock, fcntl.LOCK_UN)
            self.file_lock.close()
