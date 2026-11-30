EXAMPLE = '''# 示例：盘后选股，委托在下一交易日按开盘价撮合。
SYMBOL = "000001.SZ"


def init(context):
    context.set_benchmark("000300.SH")
    context.set_simulation_schedule(suggested_time="18:30")
    context.set_fees(
        commission_rate=0.0003,
        minimum_commission=5,
        sell_tax_rate=0.0005,
        transfer_rate=0.00001,
    )
    context.state.ordered = False
    context.log("策略初始化")


def after_trading(context):
    if context.state.ordered:
        return
    # 盘后只能读取已经结束的日 K；这里可替换为自己的选股条件。
    bar = context.current(SYMBOL, frequency="1d")
    if bar is not None:
        context.state.selected = [SYMBOL]
        context.order(SYMBOL, "buy", 100, price="open")
        context.state.ordered = True
        context.log(f"盘后选中 {SYMBOL}，下一交易日按开盘价买入")
'''
