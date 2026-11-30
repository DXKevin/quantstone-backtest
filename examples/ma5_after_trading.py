"""日 K MA5 盘后选股策略。

盘后使用已完成日 K 生成信号；委托在下一交易日按实际开盘价撮合。
"""

CANDIDATES = ("000001.SZ",)


def init(context):
    context.set_benchmark("000300.SH")
    context.set_fees(
        commission_rate=0.0003,
        minimum_commission=5,
        sell_tax_rate=0.0005,
        transfer_rate=0.00001,
    )
    context.state.selected = []
    context.state.plan = []
    context.log("MA5 策略初始化")


def after_trading(context):
    """盘后选股，为下一交易日保存交易计划。"""
    context.state.plan = []
    selected = []
    positions = {
        item["symbol"]: item
        for item in context.portfolio["positions"]
    }

    for symbol in CANDIDATES:
        # 六根日 K 同时计算上一交易日 MA5 和当日 MA5。
        bars = context.history(symbol, 6, frequency="1d")
        if len(bars) < 6:
            continue

        previous_close = bars[-2].close
        current_close = bars[-1].close
        previous_ma5 = sum(bar.close for bar in bars[-6:-1]) / 5
        current_ma5 = sum(bar.close for bar in bars[-5:]) / 5
        was_above = previous_close > previous_ma5
        is_above = current_close > current_ma5

        position = positions.get(symbol)
        quantity = position["quantity"] if position else 0
        sellable = position["sellable"] if position else 0

        if not was_above and is_above and quantity == 0:
            selected.append(symbol)
            context.state.plan.append((symbol, "buy"))
            context.log(
                f"盘后选中 {symbol}：close={current_close}, ma5={current_ma5}; "
                "下一交易日按开盘价全仓买入"
            )
        elif was_above and not is_above and sellable > 0:
            context.state.plan.append((symbol, "sell"))
            context.log(
                f"盘后移出 {symbol}：close={current_close}, ma5={current_ma5}; "
                "下一交易日按开盘价清仓"
            )

    context.state.selected = selected


def handle_bar(context):
    for symbol, side in context.state.plan:
        context.order_all(symbol, side, price="open")
    context.state.plan = []
