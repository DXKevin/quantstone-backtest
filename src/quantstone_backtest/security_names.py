"""Resolve the historically effective A-share name for result records."""
from __future__ import annotations

import re
from datetime import date, datetime


NAMECHANGE = "tushare.cn.stock.namechange"
SYMBOL_IN_MESSAGE = re.compile(r"(?<![\w.])(\d{6}\.(?:SH|SZ))(?![\w.])")


def as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


class SecurityNameResolver:
    def __init__(self, rows=()):
        self.history: dict[str, list[tuple[date, date | None, str]]] = {}
        for row in rows:
            symbol, name = str(row["ts_code"]), str(row["name"]).strip()
            self.history.setdefault(symbol, []).append(
                (as_date(row["start_date"]), as_date(row["end_date"]) if row.get("end_date") else None, name)
            )
        for intervals in self.history.values():
            intervals.sort(key=lambda item: item[0])

    def name(self, symbol: str, when) -> str | None:
        day = as_date(when)
        matches = [item for item in self.history.get(symbol, ()) if item[0] <= day and (item[1] is None or day <= item[1])]
        return max(matches, key=lambda item: item[0])[2] if matches else None

    def enrich(self, result: dict, fallback_date) -> dict:
        fallback = as_date(fallback_date)
        for trade in result.get("trades", ()):
            self._enrich_row(trade, trade.get("timestamp", fallback))
        for order in result.get("orders", ()):
            self._enrich_row(order, order.get("created_at", fallback))
        for day in result.get("position_history", ()):
            for position in day.get("positions", ()):
                self._enrich_row(position, day["date"])
        for position in result.get("account", {}).get("positions", ()):
            self._enrich_row(position, fallback)
        for entry in [*result.get("logs", ()), *result.get("warnings", ())]:
            day = entry.get("time", fallback)
            message = str(entry.get("message", ""))
            def replace_symbol(match):
                symbol = match.group(1)
                name = self.name(symbol, day)
                if name and not message[match.end():].lstrip().startswith(name):
                    return f"{symbol} {name}"
                return symbol
            # Scan the codes actually present, rather than compiling one regex
            # per loaded stock per log line (quadratic for a rotating universe).
            entry["message"] = SYMBOL_IN_MESSAGE.sub(replace_symbol, message)
        return result

    def _enrich_row(self, row: dict, when) -> None:
        symbol = str(row.get("symbol", ""))
        name = self.name(symbol, when)
        if name:
            row["name"] = name
