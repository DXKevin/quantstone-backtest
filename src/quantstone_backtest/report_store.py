"""Rebuildable report read index. Original result.json remains the export source."""
from collections import defaultdict
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import threading
from uuid import uuid4

from .performance import performance_metrics
from .storage import file_revision, read_json

_lock = threading.RLock()


def report_index(directory: Path) -> Path:
    target = directory / "report.sqlite"
    revision = "v1:" + file_revision([directory / "result.json"])
    with _lock:
        if target.exists():
            try:
                with sqlite3.connect(target) as db:
                    row = db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()
                    if row and row[0] == revision:
                        return target
            except sqlite3.DatabaseError:
                pass  # Derived index can always be rebuilt from the original report.
        result = read_json(directory / "result.json") or {}
        temporary = directory / f".report-{uuid4().hex}.sqlite"
        try:
            with sqlite3.connect(temporary) as db:
                db.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY,value TEXT)")
                db.execute("CREATE TABLE details (section TEXT,day TEXT,ordinal INTEGER,payload TEXT)")
                for section, key in (("trades", "trades"), ("positions", "position_history"), ("logs", "logs")):
                    db.executemany("INSERT INTO details VALUES (?,?,?,?)", (
                        (section, str(row.get("date") or row.get("timestamp") or row.get("time") or "")[:10],
                         index, json.dumps(row, ensure_ascii=False))
                        for index, row in enumerate(result.get(key) or [])
                    ))
                db.execute("CREATE INDEX detail_dates ON details(section,day DESC,ordinal)")
                days = defaultdict(lambda: defaultdict(Decimal))
                for trade in result.get("trades", []):
                    days[trade["timestamp"][:10]][trade["side"]] += Decimal(str(trade["price"])) * Decimal(str(trade["quantity"]))
                summary = {key: value for key, value in result.items()
                           if key not in {"orders", "trades", "position_history", "logs"}}
                summary["account"] = {**result.get("account", {}), "positions": []}
                summary.update(lazy_details=True, orders=[], position_history=[], logs=[],
                               trades=[{"timestamp": day, "side": side, "price": str(amount), "quantity": 1}
                                       for day, sides in sorted(days.items()) for side, amount in sides.items()],
                               performance=performance_metrics(result.get("equity_curve", []), result.get("trades", [])))
                db.executemany("INSERT INTO metadata VALUES (?,?)", (
                    ("revision", revision), ("summary", json.dumps(summary, ensure_ascii=False)),
                ))
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
        return target


def summary(directory):
    path = report_index(directory)
    with sqlite3.connect(path) as db:
        return json.loads(db.execute("SELECT value FROM metadata WHERE key='summary'").fetchone()[0])


def details(directory, section, start="", end="", page=1, page_size=30):
    if section not in {"trades", "positions", "logs"}:
        raise ValueError("未知明细类型")
    path = report_index(directory) if (directory / "result.json").exists() else directory / "live.sqlite"
    if not path.exists():
        return {"items": [], "total": 0, "page": 1, "pages": 1, "page_size": page_size}
    where = "section=? AND day>=? AND day<=?"
    args = (section, start or "", end or "9999-12-31")
    with sqlite3.connect(path) as db:
        total = db.execute(f"SELECT count(*) FROM details WHERE {where}", args).fetchone()[0]
        pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, pages)
        rows = db.execute(f"SELECT payload FROM details WHERE {where} ORDER BY day DESC,ordinal LIMIT ? OFFSET ?",
                          (*args, page_size, (page-1)*page_size))
        return {"items": [json.loads(row[0]) for row in rows], "total": total, "page": page,
                "pages": pages, "page_size": page_size}
