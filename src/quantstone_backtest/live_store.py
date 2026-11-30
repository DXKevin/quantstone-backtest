"""Append-only, transactional detail snapshots while a worker is running."""
import json
import sqlite3
import time
import threading

from .models import jsonable


class LiveWriter:
    def __init__(self, directory):
        self.path = directory / "live.sqlite"
        self.offsets = dict(trades=0, positions=0, logs=0)
        self.last_write = 0.0
        self.resolver = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.error = None
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS details (section TEXT,day TEXT,ordinal INTEGER,payload TEXT)")
            db.execute("CREATE INDEX IF NOT EXISTS detail_dates ON details(section,day DESC,ordinal)")
            db.execute("CREATE INDEX IF NOT EXISTS detail_ordinals ON details(section,ordinal DESC)")
            db.execute("DELETE FROM details")

    def start(self, engine):
        def publish():
            while not self.stop.wait(.2):
                try:
                    self.flush(engine)
                except Exception as exc:
                    self.error = exc
                    return
        self.thread = threading.Thread(target=publish, daemon=True)
        self.thread.start()

    def close(self, engine):
        self.stop.set()
        self.thread.join()
        self.flush(engine, force=True)
        if self.error:
            raise self.error

    def flush(self, engine, force=False):
        with self.lock:
            self._flush(engine, force)

    def _flush(self, engine, force=False):
        now = time.monotonic()
        if not force and now - self.last_write < .2:
            return
        rows = []
        offsets = {}
        for section, source in (("trades", engine.exchange.fills), ("positions", engine.position_history), ("logs", engine.logs)):
            offsets[section] = len(source)
            for index in range(self.offsets[section], offsets[section]):
                row = jsonable(source[index])
                if self.resolver:
                    key = "position_history" if section == "positions" else section
                    self.resolver().enrich({key: [row]}, engine.now.date())
                day = str(row.get("date") or row.get("timestamp") or row.get("time") or "")[:10]
                rows.append((section, day, index, json.dumps(row, ensure_ascii=False)))
        if rows:
            with sqlite3.connect(self.path) as db:
                db.executemany("INSERT INTO details VALUES (?,?,?,?)", rows)
            self.offsets = offsets
        self.last_write = now


def recent_logs(directory):
    path = directory / "live.sqlite"
    if not path.exists():
        return []
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT payload FROM details WHERE section='logs' ORDER BY ordinal DESC LIMIT 100").fetchall()
    return [json.loads(row[0]) for row in reversed(rows)]
