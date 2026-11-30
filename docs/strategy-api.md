# Python 策略接口

策略是包含约定函数的 Python 源码文件，可在 Web 编辑器中运行。函数均为普通同步函数。普通策略只需处理初始化、盘前、行情和盘后阶段，不需要处理委托回报或成交回报。至少实现盘前、行情或盘后回调之一。

```python
# 示例：盘后选股，下一交易日 handle_bar 下单并按开盘价撮合。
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
```

### 基础生命周期

| 接口 | 说明 |
| --- | --- |
| `init(context)` | 整个回测执行一次；可读取预热历史 |
| `before_trading(context)` | 每个交易日 09:00 执行，先完成可卖数量结转 |
| `before_open(context)` | 每个交易日 09:25 执行，可使用截至该时点的竞价因子；当日日线尚未完成 |
| `handle_bar(context)` | 日线每天提交一次当天交易计划（内部排序时间为09:30，并非还原盘中过程）；分钟按09:31–11:30、13:01–15:00调用；无预加载股票也会触发 |
| `after_trading(context)` | 每个交易日 15:01 执行 |
| `on_finish(context)` | 所有交易日结束、剩余订单到期后执行，禁止再下单 |

### 可选高级回调

系统内部始终维护订单和成交生命周期，用于账户记账、结果展示和审计。普通策略不必实现下面两个回调；只有需要记录拒单或成交结果、更新下次交易计划的策略才使用它们；这些回调中不得直接下单或撤单。

| 接口 | 说明 |
| --- | --- |
| `on_order(context, order)` | 接受、拒绝、成交、撤销、到期回报；得到订单副本 |
| `on_trade(context, trade)` | 成交记账完成后执行，此时账户已经更新 |

`context.now` 为有时区模拟时间；`context.frequency` 为 `1d` 或 `1m`。自定义状态和选股结果放到 `context.state`。不要求配置股票池或订阅行情。旧双参数 `handle_bar(context, bars)` 兼容保留，日线 bars 为上一交易日及以前最近已完成的行情；分钟 bars 为该时点已结束的行情，可能为空；`context.symbols` 仅是已加载代码的兼容视图，不是全市场股票列表。

`context.current(symbol, frequency=None)` 返回最近已完成的 Bar，没有历史时返回 None。日线 handle_bar 中截至上一交易日，盘后才包含当日完整日线。它不保证是当前交易日的 Bar；有停牌或缺口时应检查 Bar.end。首次查询或下单会由后台加载该股票，并自动继续回放、撮合和估值。

`context.set_fees(commission_rate=0.0003, minimum_commission=5, sell_tax_rate=0.0005, transfer_rate=0.00001)` 只允许在 init 中首次下单前调用；省略的参数使用上述默认值。不调用则使用默认费率。结果保存 effective_fees 及 loaded_symbols，便于复查。

`context.set_benchmark("000300.SH")` 在 `init` 中声明本次回测的绩效基准。系统后台自动读取指数日线，分钟策略也按每日收盘指数计算基准净值和超额收益；策略无需订阅指数行情。未调用时结果只计算策略自身收益，不使用隐式默认指数。

`context.set_simulation_schedule(suggested_time="18:30", timezone="Asia/Shanghai")` 只允许在 `init` 中调用，用来声明基于该策略创建模拟盘时建议的自动运行时间。时间采用 24 小时制并精确到分钟。它只提供默认值，创建模拟盘时仍可改为手工运行或其他时间；实际执行前仍会由数据服务确认下一交易日数据已经发布。

`context.history(symbol, count=20, frequency=None)` 返回已完成 Bar 的 tuple。数量不足时返回已有数据，不回填未来数据。分钟任务可以指定 `frequency="1d"`。目前日线任务不加载分钟线；所有任务的分钟历史都不预取开始日前数据。

`context.order(symbol, side, quantity, limit_price=None, *, price="open")` 返回订单编号；普通策略可以忽略返回值。无需预先查询或订阅股票，side 为 `buy/sell`，quantity 单位为股。`price="open"` 日线 handle_bar 中表示按当天开盘价（由撮合引擎读取）尝试成交；分钟模式按下一根 K 线开盘价成交。无 limit_price 时在对应开盘事件尝试成交；有 limit_price 时仍使用实际开盘价，但只有开盘价满足限价才成交。没有已知参考价时需要限价，否则拒单。账户拒绝会保留订单记录和原因，并可在网页订单明细或 `context.orders()` 中查询；参数格式错误直接抛异常，使策略失败。

`context.order_all(symbol, side, *, price="open")` 用于全仓交易。买入股数会按照下一次实际开盘撮合价、交易费用和 A 股 100 股整手规则动态计算，避免跳空高开导致手工估算的委托被拒；卖出时提交该股票的全部可卖持仓，并继续遵守 T+1。公司行动可能产生小数股，全仓卖出可一次清空这些小数股，普通 `order` 仍只接受整数股数。

所有 `order/order_all/order_value` 只能在 `handle_bar` 中调用，其他回调会明确报错。盘前或 `after_trading` 只选股和保存 `context.state` 中的计划，下一交易日 `handle_bar` 提交计划。最后一天的盘后计划不生成订单。引擎自身的成交、撤销和到期不受策略回调规范限制。

外部 SDK、文件和自建数据接口由策略作者负责时点正确性；引擎不拦截。内部 `history` 始终只返回已完成 K 线，没有开盘半根Bar对象。

首版按需加载以单股票、完整任务区间为缓存单位；策略只能查询模拟时点已完成的部分。回测框架不限制加载股票数量、分钟线数量或区间与股票数的乘积；实际能力取决于数据服务和运行环境。真实数据缺失会明确失败。全市场选股数据接口尚未提供。

不提供策略撤单接口；未成交委托自动结束并释放冻结。`context.orders()` 返回订单列表副本。

`context.order_value(symbol, value, price="open")` 按含费现金预算买入。在提交时冻结预算，下一次开盘按实际价计算100股整手数量；不使用其他订单的冻结资金。预算不足一手会拒单。

`context.order(..., price="vwap")` 与 `context.order_all(symbol, "sell", price="vwap")` 支持全天均价卖出。仅允许卖出，不支持附加限价；委托必须在该日日线开盘时或更早提交（日线 handle_bar 为09:30），晚于开盘提交则拒绝，不顺延。15:00用已完成日线的成交额/成交量撮合并记账；缺失有效均价/成交量则拒单，不使用开盘价替代。遵守T+1、冻结和不利跌停约束，不模拟逐笔执行。

`context.portfolio` 是字典快照，含 initial_cash/cash/available_cash/frozen_cash/market_value/equity/net_value/realized_pnl/unrealized_pnl/total_pnl/total_fees/positions。内部金额是 Decimal，API 导出时为字符串，避免隐式浮点误差。

`context.log(message)` 记录带模拟时间的日志；最多 10000 条，每条最多 4000 字符。标准 print 输出也会被捕获并限制大小。

初始账户为空，不支持融资融券和外部入出金。本版策略依赖使用工作进程所在 Python 环境；依赖安装由项目维护者管理。

### 单次执行窗口

- 日线 open 只尝试当天开盘；分钟 open 只尝试下一根市场分钟K线开盘。缺少该股票行情、限价不满足或不利涨跌停时到期，资金不足时拒绝，均释放冻结并记录原因，不等待后续行情重试。
- 午休前产生的分钟委托可在下午第一根开盘执行；15:00后的委托没有当日下一根，在盘后结束，不跨交易日。
- vwap 只在计划当日收盘执行一次，不提前使用卖款。分钟模式09:31才首次调用handle_bar，因此不能提交当天全天均价计划。
- 交易时钟独立于个股行情。停牌/分钟缺口不会把委托执行时间推迟到该股票的下一根有数据的K线。

## 警告日志

调用 context.warn("提示内容") 将消息写入“警告日志”，context.log 仍写入正常日志。引擎的停牌核验及数据异常也使用警告通道；导致任务终止的异常同时在错误日志显示。警告逐条写入运行目录 warning.log，因此任务失败也能查看。成功报告包含 warnings 字段，Excel 的运行日志表通过来源列区分警告。
