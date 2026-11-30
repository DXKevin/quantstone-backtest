EXAMPLE = '''# 示例：盘后选股，下一交易日 handle_bar 下单并按开盘价撮合。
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
    context.state.selected = []
    context.log("策略初始化")


def after_trading(context):
    if context.state.ordered:
        return
    # 盘后只能读取已经结束的日 K；这里可替换为自己的选股条件。
    bar = context.current(SYMBOL, frequency="1d")
    if bar is not None:
        context.state.selected = [SYMBOL]
        context.log(f"盘后选中 {SYMBOL}，下一交易日按开盘价买入")


def handle_bar(context):
    if context.state.selected and not context.state.ordered:
        context.order(SYMBOL, "buy", 100, price="open")
        context.state.ordered = True
'''
