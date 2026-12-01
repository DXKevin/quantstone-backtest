# 因子研究（第一版）

`quantstone_factor` 是研究平台中的独立 Python 包，不依赖回测账户或撮合引擎。共用 Web 和访问校验；计算使用独立进程组，取消会停止其子进程。当前实现工程管理、Python 编辑、外部程序运行、不可变运行快照、质量统计、分布、明细查询与 Parquet 导出。尚未实现 IC、收益标签、分组收益、中性化、参数搜索及审批入库；正式因子库仍属于下一阶段。

## 存储边界

- `var/factors/<id>/`：私有因子工程。`factor.json` 存放元信息、参数及运行方式；`factor.py` 是页面编辑的计算入口，可在同目录增加 Python 辅助模块。
- `var/factor-runs/<id>/`：每次研究独立保存配置、入口和辅助 Python 源码快照、源码 SHA-256、原生程序副本和 SHA-256、日志、输出 Parquet、结果索引及汇总。
- 原始数据留在原路径，由因子程序直接读取；系统不复制输入数据，不强制按日期或股票拆分任务。
- 私有工程和结果沿用仓库 `/var/` 忽略规则，不提交到 GitHub。正式因子库不写入 quantstone-data；本版未创建正式库。

源码快照包括工程中 `.py` 文件，排除 `.venv`、`target`、`data`、`.git`、`__pycache__` 目录和解析到工程外的文件。原生模式保留运行的程序副本，不负责构建 Rust 工程。Python 第三方依赖使用当前服务的虚拟环境；外部输入数据和系统动态库尚未锁定版本，因此快照并不保证跨环境、上游数据修订后的完全复现。

## Python 接口

```python
def compute(context):
    # start/end: datetime.date；params: JSON 参数对象。
    # 在这里调用数据 SDK、读取本地数据或组织批量计算。
    context.emit([
        {
            "symbol": "000001.SZ",
            "as_of": "2026-01-05T09:24:59+08:00",
            "available_at": "2026-01-05T09:25:00+08:00",
            "value": 1.2,
        }
    ])
    context.progress(1, 1, "完成")
    context.log("计算完成")
    context.warn("数据异常说明")
```

上述值仅展示接口，不是任何实际因子或研究结论。页面新建工程提供 CSV 输入模板，未设置输入时明确报错，不生成虚构研究数据。

`emit` 接受一批记录，多次调用写入同一 Parquet；建议按批次输出。没有回测 `handle_bar` 回调限制。程序自行决定清洗、窗口、排序、分组及并行方式。

## 外部程序协议 v1

运行方式：选择“Rust / 本地可执行程序”，填写已编译程序的绝对路径。框架执行 `程序快照 任务JSON路径`，不经过 shell。

任务 JSON 含 `protocol=1`、`start`、`end`、`params`、`output_path`、`progress_path`、`warning_path`。程序直接读取原始数据，将标准列写入 `output_path` 的 Parquet，成功退出返回0；非零退出标为失败。stdout/stderr 分别写正常日志和错误日志；可向 warning_path 追加警告文本。

程序可通过临时文件加原子重命名更新 progress_path，格式为 `{"stage":"computing","completed":1,"total":10,"message":"正在计算"}`。框架不编造进度；不提供进度的程序只显示计算中。

结果必须含 `symbol`、`as_of`、`available_at`、`value`。时间可用 ISO8601 字符串或带时区 Arrow timestamp；值为可转成有限浮点数的值或 null。

## 结果校验和显示

- 观测日期按 Asia/Shanghai 判断，应处于所选区间；时间必须有时区，available_at 不早于 as_of。
- 同一股票、同一实际观测时点只能一条，使用 UTC 规范化后检查重复。
- 空白股票代码、NaN/无穷值、重复或空结果导致失败；显式 null 允许并写警告。
- 计算结束后按批扫描 Parquet，建立分页查询索引；校验完成前不提供结果导出。
- 质量页展示记录数、证券数、观测天数、有效值占比、均值、总体标准差、分布和每日统计。没有预期股票池时，不把有效值占比称作覆盖率。
- 数据索引的时间使用 UTC；页面转换为上海时间。原始 Parquet 保留程序输出格式。
- 正常/警告/错误日志在运行中轮询，显示最近约32KB；完整日志留在运行目录。完整因子结果在计算及校验结束后可查看。

当前因子可自行访问外部数据，时点字段校验不等于防止未来数据泄漏。每个因子的原始数据可用时间、特殊清洗和计算含义仍由作者定义。

## 验证

`.venv/bin/python -m pytest -q tests/test_factors.py` 验证实际进程执行、代码快照、批量输出统计、校验失败、取消和原生程序协议。`scripts/factor_smoke.py` 使用临时服务和测试数据验证页面；不写实际研究目录。
