"""Generate a readable, multi-sheet workbook for a completed backtest."""

from __future__ import annotations

from io import BytesIO
from math import isfinite
from numbers import Number

import xlsxwriter

from .performance import performance_metrics

PERFORMANCE_COLUMNS = [
    ("total_return", "策略收益", "percent"),
    ("benchmark_return", "基准收益", "percent"),
    ("annualized_return", "策略年化收益率", "percent"),
    ("benchmark_annualized_return", "基准年化收益", "percent"),
    ("alpha", "Alpha", "number"),
    ("beta", "Beta", "number"),
    ("sharpe", "Sharpe", "number"),
    ("sortino", "Sortino", "number"),
    ("information_ratio", "Information Ratio", "number"),
    ("annualized_volatility", "Volatility", "percent"),
    ("max_drawdown", "最大回撤", "percent"),
    ("tracking_error", "Tracking Error", "percent"),
    ("downside_risk", "Downside Risk", "percent"),
    ("positive_day_rate", "胜率", "percent"),
    ("trade_win_rate", "次胜率", "percent"),
]


def _number(value):
    if value is None or value == "":
        return ""
    if isinstance(value, Number):
        return value if isfinite(float(value)) else str(value)
    try:
        converted = float(value)
        return converted if isfinite(converted) else str(value)
    except (TypeError, ValueError):
        return value


def _timestamp(value):
    return str(value or "").replace("T", " ")[:19]


def _fees(trade):
    return sum(float(value) for value in (trade.get("fees") or {}).values())


class WorkbookWriter:
    def __init__(self, output):
        self.book = xlsxwriter.Workbook(output, {
            "in_memory": True, "strings_to_formulas": False, "strings_to_urls": False,
        })
        self.header = self.book.add_format({
            "bold": True, "font_color": "#ffffff", "bg_color": "#315fb5",
            "border": 1, "border_color": "#d6dce8", "align": "center",
        })
        self.title = self.book.add_format({"bold": True, "font_color": "#17233d", "bg_color": "#eef3fb"})
        self.date = self.book.add_format({"num_format": "yyyy-mm-dd"})
        self.money = self.book.add_format({"num_format": "#,##0.00;[Red]-#,##0.00"})
        self.number = self.book.add_format({"num_format": "0.0000"})
        self.ratio = self.book.add_format({"num_format": "0.00"})
        self.percent = self.book.add_format({"num_format": "0.00%;[Red]-0.00%"})

    def table(self, name, headers, rows, widths=None):
        sheet = self.book.add_worksheet(name)
        sheet.hide_gridlines(2)
        sheet.freeze_panes(1, 0)
        sheet.set_row(0, 24)
        for column, header in enumerate(headers):
            sheet.write(0, column, header, self.header)
        for row_index, row in enumerate(rows, 1):
            for column, value in enumerate(row):
                sheet.write(row_index, column, value)
        if rows:
            sheet.autofilter(0, 0, len(rows), len(headers) - 1)
        for column, width in enumerate(widths or [16] * len(headers)):
            sheet.set_column(column, column, width)
        return sheet

    def performance_table(self, metrics):
        sheet = self.book.add_worksheet("绩效指标")
        sheet.hide_gridlines(2)
        sheet.freeze_panes(1, 0)
        sheet.set_row(0, 28)
        sheet.set_row(1, 24)
        for column, (key, label, kind) in enumerate(PERFORMANCE_COLUMNS):
            sheet.write(0, column, label, self.header)
            value = metrics.get(key)
            if value is None or not isinstance(value, Number) or not isfinite(float(value)):
                sheet.write(1, column, "—")
            else:
                sheet.write_number(1, column, float(value), self.percent if kind == "percent" else self.ratio)
            sheet.set_column(column, column, max(13, len(label) + 4))
        return sheet


def export_workbook(run: dict) -> bytes:
    """Return an XLSX workbook with one worksheet per result category."""
    result = run.get("result") or {}
    if not result:
        raise ValueError("回测尚无可导出的结果")
    output = BytesIO()
    writer = WorkbookWriter(output)

    info = [
        ["策略", run.get("name", "")], ["开始日期", run.get("start", "")],
        ["结束日期", run.get("end", "")], ["频率", run.get("frequency", "")],
        ["品种", run.get("instrument_type", "")], ["市场", run.get("market", "")],
        ["基准", (result.get("benchmark") or {}).get("symbol", "未设置")],
        ["任务编号", run.get("id", "")], ["创建时间", _timestamp(run.get("created_at"))],
        ["完成时间", _timestamp(run.get("finished_at"))],
    ]
    writer.table("回测信息", ["项目", "值"], info, [18, 42])

    metrics = performance_metrics(result.get("equity_curve") or [], result.get("trades") or [])
    writer.performance_table(metrics)

    account = result.get("account") or {}
    account_labels = [
        ("initial_cash", "初始资金"), ("available_cash", "可用资金"),
        ("market_value", "持仓市值"), ("equity", "账户总资产"),
        ("realized_pnl", "已实现盈亏"), ("unrealized_pnl", "未实现盈亏"),
        ("total_pnl", "累计盈亏"), ("total_fees", "累计费用"), ("net_value", "最新净值"),
    ]
    writer.table("账户摘要", ["项目", "值"], [[label, _number(account.get(key))] for key, label in account_labels], [24, 24])

    equity_rows = [[
        row.get("date", ""), _number(row.get("equity")), _number(row.get("net_value")),
        _number(row.get("benchmark_net_value")), _number(row.get("excess_net_value")),
    ] for row in result.get("equity_curve", [])]
    writer.table("净值曲线", ["日期", "账户权益", "策略净值", "基准净值", "超额净值"], equity_rows, [14, 18, 16, 16, 16])

    trade_rows = []
    for trade in result.get("trades", []):
        timestamp = _timestamp(trade.get("timestamp"))
        price, quantity = _number(trade.get("price")), _number(trade.get("quantity"))
        amount = price * quantity if isinstance(price, Number) and isinstance(quantity, Number) else ""
        trade_rows.append([
            timestamp[:10], timestamp[11:], trade.get("symbol", ""), trade.get("name", ""),
            "买入" if trade.get("side") == "buy" else "卖出", price, quantity, amount,
            _fees(trade), _number(trade.get("realized_pnl")), trade.get("order_id", ""), trade.get("id", ""),
        ])
    writer.table("成交明细", ["日期", "时间", "股票代码", "股票名称", "方向", "成交价", "成交数量", "成交金额", "费用", "平仓盈亏", "委托编号", "成交编号"], trade_rows, [13, 11, 14, 16, 9, 12, 13, 16, 12, 14, 34, 34])

    position_rows = []
    for day in result.get("position_history", []):
        positions = day.get("positions") or [{}]
        for position in positions:
            position_rows.append([
                day.get("date", ""), _number(day.get("equity")), _number(day.get("cash")),
                _number(day.get("market_value")), _number(day.get("total_pnl")),
                position.get("symbol", ""), position.get("name", ""), _number(position.get("quantity")),
                _number(position.get("sellable")), _number(position.get("average_cost")),
                _number(position.get("price")), _number(position.get("market_value")),
                _number(position.get("unrealized_pnl")),
            ])
    writer.table("历史持仓", ["日期", "总资产", "现金", "持仓市值", "累计盈亏", "股票代码", "股票名称", "数量", "可卖数量", "成本价", "收盘价", "市值", "浮动盈亏"], position_rows, [13, 16, 16, 16, 16, 14, 16, 13, 13, 12, 12, 16, 16])

    log_rows = [[_timestamp(row.get("time")), "运行日志", row.get("message", "")] for row in result.get("logs", [])]
    log_rows.extend([["", "标准输出", line] for line in str(run.get("console") or "").splitlines()])
    log_rows.extend([["", "错误输出", line] for line in str(run.get("error_console") or "").splitlines()])
    if run.get("error"):
        log_rows.append(["", "任务错误", run["error"]])
    log_rows.extend([_timestamp(row.get("time")), "警告日志", row.get("message", "")] for row in result.get("warnings", []))
    sheet = writer.table("运行日志", ["时间", "来源", "内容"], log_rows, [22, 14, 100])
    sheet.set_column(2, 2, 100, writer.book.add_format({"text_wrap": True, "valign": "top"}))

    writer.book.close()
    return output.getvalue()
