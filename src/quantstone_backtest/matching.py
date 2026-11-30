from __future__ import annotations

from collections import deque
from dataclasses import replace
from datetime import time

from .account import Account
from .models import Bar, Fill, Order, ZERO, decimal, display_shares, money


class MatchingEngine:
    """Opening-price execution; no OHLC path or future bar-volume assumptions."""

    def __init__(self, account: Account):
        self.account = account
        self.orders: dict[str, Order] = {}
        self.fills: list[Fill] = []
        self.reports = deque()

    def submit(self, symbol, side, quantity, timestamp, reference_price, limit_price=None, *,
               allow_fractional=False, price_type="open") -> str:
        if side not in ("buy", "sell"):
            raise ValueError("side 必须是 buy 或 sell")
        if allow_fractional and not isinstance(quantity, int):
            quantity = decimal(quantity)
        if isinstance(quantity, bool) or (not allow_fractional and not isinstance(quantity, int)) or quantity <= 0:
            raise ValueError("quantity 必须为正整数股数")
        price = decimal(limit_price) if limit_price is not None else None
        if price is not None and price <= ZERO:
            raise ValueError("限价必须大于零")
        if price_type not in ("open", "vwap"):
            raise ValueError("委托价格类型仅支持 open 或 vwap")
        if price_type == "vwap" and (side != "sell" or price is not None):
            raise ValueError("vwap 仅支持无附加限价的全天均价卖出")
        reference = decimal(reference_price) if reference_price is not None else price
        order = Order(
            f"O{len(self.orders) + 1:06d}", symbol, side, quantity, timestamp,
            reference or ZERO, price, price_type=price_type,
        )
        self.orders[order.id] = order
        try:
            if len(self.orders) > 100_000:
                raise ValueError("单次回测订单超过上限")
            if price_type == "vwap" and timestamp.time() > time(9, 30):
                raise ValueError("全天均价卖单必须在当日交易计划阶段提交，不能追溯全天成交")
            if reference is None or reference <= ZERO:
                raise ValueError("无已知参考价，请先等待行情或提供限价")
            if side == "buy" and quantity % 100:
                raise ValueError("本版买入数量必须为 100 股的整数倍")
            if side == "sell" and quantity % 100:
                p = self.account.positions.get(symbol)
                if p is None or quantity != p.available:
                    raise ValueError("零股卖出必须一次卖完可卖持仓")
            self.account.reserve(order)
        except ValueError as exc:
            order.status = "rejected"
            order.reason = str(exc)
        order.updated_at = timestamp
        self.reports.append(("order", replace(order)))
        return order.id

    def submit_all(self, symbol, side, timestamp, reference_price, *, price_type="open") -> str:
        """Submit an order whose buy size is resolved from cash at the actual opening price."""
        if side == "sell":
            position = self.account.positions.get(symbol)
            quantity = display_shares(position.available) if position else 0
            if quantity <= 0:
                raise ValueError("没有可卖持仓")
            return self.submit(
                symbol, side, quantity, timestamp, reference_price,
                allow_fractional=True, price_type=price_type,
            )
        if side != "buy":
            raise ValueError("side 必须是 buy 或 sell")
        if price_type != "open":
            raise ValueError("买入价格类型仅支持 open")
        reference = decimal(reference_price) if reference_price is not None else None
        order = Order(
            f"O{len(self.orders) + 1:06d}", symbol, side, 0, timestamp,
            reference or ZERO, sizing="all_cash", price_type=price_type,
        )
        self.orders[order.id] = order
        try:
            if len(self.orders) > 100_000:
                raise ValueError("单次回测订单超过上限")
            if reference is None or reference <= ZERO:
                raise ValueError("无已知参考价，请先等待行情")
            if self.account.available_cash <= ZERO:
                raise ValueError("没有可用资金")
            self.account.reserve(order)
        except ValueError as exc:
            order.status = "rejected"
            order.reason = str(exc)
        order.updated_at = timestamp
        self.reports.append(("order", replace(order)))
        return order.id

    def submit_value(self, symbol, value, timestamp, reference_price):
        """Reserve a cash budget, including fees; size at the actual next open."""
        budget = money(value)
        if budget <= ZERO:
            raise ValueError("买入预算必须大于零")
        order = Order(f"O{len(self.orders) + 1:06d}", symbol, "buy", 0, timestamp,
                      decimal(reference_price or ZERO), sizing="cash_budget", cash_budget=budget)
        self.orders[order.id] = order
        try:
            if len(self.orders) > 100_000:
                raise ValueError("单次回测订单超过上限")
            if order.reference_price <= ZERO:
                raise ValueError("无已知参考价，请先等待行情")
            self.account.reserve(order)
        except ValueError as exc:
            order.status, order.reason = "rejected", str(exc)
        order.updated_at = timestamp
        self.reports.append(("order", replace(order)))
        return order.id

    def _all_cash_quantity(self, order, price):
        usable = self.account.available_cash + self.account.reservations.get(order.id, ZERO)
        if order.cash_budget is not None:
            usable = min(usable, order.cash_budget)
        lots = int(usable / (price * 100))
        while lots > 0:
            quantity = lots * 100
            notional = money(price * quantity)
            if notional + self.account.fees.total("buy", notional) <= usable:
                return quantity
            lots -= 1
        return 0

    def cancel(self, order_id, timestamp):
        order = self.orders.get(order_id)
        if order is None:
            raise ValueError("订单不存在")
        if order.status != "accepted":
            return False
        self._finish(order, "cancelled", "策略撤单", timestamp)
        return True

    def apply_corporate_action(self, symbol, ratio, timestamp):
        # Pre-action prices and quantities are not valid orders after ex-date.
        for order in self.orders.values():
            if order.status == "accepted" and order.symbol == symbol:
                self._finish(order, "cancelled", "公司行动生效，原委托已取消", timestamp)
        return self.account.reinvest_distribution(symbol, ratio)

    def _finish(self, order, status, reason, timestamp):
        self.account.release(order)
        order.status, order.reason, order.updated_at = status, reason, timestamp
        self.reports.append(("order", replace(order)))

    def match(self, bars: dict[str, Bar], timestamp, *, price_type="open", missing_reason=None):
        # Snapshot before executing any order. Strategy callbacks cannot join this open.
        eligible = [o for o in self.orders.values() if o.status == "accepted"
                    and o.price_type == price_type and o.created_at <= timestamp]
        if price_type == "open":
            self.account.mark({s: b.open for s, b in bars.items()})
        for order in eligible:
            bar = bars.get(order.symbol)
            if bar is None:
                self._finish(order, "expired", missing_reason(order.symbol, timestamp) if missing_reason else "本次执行缺少有效行情，委托不顺延", timestamp)
                continue
            if price_type == "vwap" and (bar.frequency != "1d" or timestamp != bar.end):
                continue
            price = bar.open if price_type == "open" else bar.vwap
            if price is None or (price_type == "vwap" and bar.volume <= 0):
                self._finish(order, "rejected", "缺少有效全天成交均价或成交量", timestamp)
                continue
            if order.limit_price is not None:
                if order.side == "buy" and price > order.limit_price:
                    self._finish(order, "expired", "本次开盘价高于买入限价", timestamp)
                    continue
                if order.side == "sell" and price < order.limit_price:
                    self._finish(order, "expired", "本次开盘价低于卖出限价", timestamp)
                    continue
            # Conservative model: do not assume a fill at the adverse daily limit.
            if order.side == "buy" and bar.upper_limit is not None and price >= bar.upper_limit:
                self._finish(order, "expired", "本次价格触及涨停，买入未成交", timestamp)
                continue
            if order.side == "sell" and bar.lower_limit is not None and price <= bar.lower_limit:
                self._finish(order, "expired", "本次价格触及跌停，卖出未成交", timestamp)
                continue
            if order.sizing in ("all_cash", "cash_budget"):
                order.quantity = self._all_cash_quantity(order, price)
                if order.quantity == 0:
                    self._finish(order, "rejected", "可用资金不足以买入一手", timestamp)
                    continue
            if not self.account.can_pay(order, price):
                self._finish(order, "rejected", "开盘价格变化后资金不足", timestamp)
                continue
            notional = money(price * order.quantity)
            fees = self.account.fees.calculate(order.side, notional)
            realized_pnl = self.account.sale_realized_pnl(order.symbol, order.quantity, price, fees) if order.side == "sell" else ZERO
            fill = Fill(f"F{len(self.fills) + 1:06d}", order.id, order.symbol, order.side,
                        order.quantity, price, timestamp, fees, realized_pnl)
            self.account.apply_fill(order, fill)
            self.fills.append(fill)
            order.status, order.filled_quantity, order.updated_at = "filled", order.quantity, timestamp
            self.reports.append(("order", replace(order)))
            self.reports.append(("trade", fill))

    def expire(self, timestamp, reason="回测结束，未成交"):
        for order in self.orders.values():
            if order.status == "accepted":
                self._finish(order, "expired", reason, timestamp)
