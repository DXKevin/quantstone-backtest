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
            db.execute("""CREATE TABLE IF NOT EXISTS trade_totals (
                day TEXT PRIMARY KEY,
                buy REAL NOT NULL DEFAULT 0,
                sell REAL NOT NULL DEFAULT 0,
                trade_count INTEGER NOT NULL DEFAULT 0
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS detail_dates ON details(section,day DESC,ordinal)")
            db.execute("CREATE INDEX IF NOT EXISTS detail_ordinals ON details(section,ordinal DESC)")
            db.execute("DELETE FROM details")
            db.execute("DELETE FROM trade_totals")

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
        trade_totals = {}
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
                if section == "trades":
                    totals = trade_totals.setdefault(day, {"buy": 0.0, "sell": 0.0, "trade_count": 0})
                    side = str(row.get("side", ""))
                    if side in {"buy", "sell"}:
                        totals[side] += float(row.get("price", 0)) * float(row.get("quantity", 0))
                    totals["trade_count"] += 1
        if rows:
            with sqlite3.connect(self.path) as db:
                db.executemany("INSERT INTO details VALUES (?,?,?,?)", rows)
                db.executemany("""INSERT INTO trade_totals(day,buy,sell,trade_count) VALUES (?,?,?,?)
                    ON CONFLICT(day) DO UPDATE SET
                        buy=trade_totals.buy+excluded.buy,
                        sell=trade_totals.sell+excluded.sell,
                        trade_count=trade_totals.trade_count+excluded.trade_count
                """, ((day, values["buy"], values["sell"], values["trade_count"])
                        for day, values in trade_totals.items()))
            self.offsets = offsets
        self.last_write = now


def recent_logs(directory):
    path = directory / "live.sqlite"
    if not path.exists():
        return []
    try:
        with sqlite3.connect(path) as db:
            rows = db.execute("SELECT payload FROM details WHERE section='logs' ORDER BY ordinal DESC LIMIT 100").fetchall()
    except sqlite3.OperationalError:
        # The worker can create the database file just before LiveWriter creates
        # its schema. Polling during that short initialization window should
        # behave like an empty log rather than fail the job status request.
        return []
    return [json.loads(row[0]) for row in reversed(rows)]


def daily_trade_totals(directory):
    path = directory / "live.sqlite"
    if not path.exists():
        return []
    try:
        with sqlite3.connect(path) as db:
            rows = db.execute(
                "SELECT day,buy,sell,trade_count FROM trade_totals ORDER BY day"
            ).fetchall()
    except sqlite3.OperationalError:
        return []
    return [dict(date=day, buy=buy, sell=sell, trade_count=count)
            for day, buy, sell, count in rows]
