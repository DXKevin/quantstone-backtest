"""Date-aware result universe, shared by Python and native computations."""
from collections import Counter, defaultdict
from datetime import date, datetime
import os
from zoneinfo import ZoneInfo


def day(value):
    return value.date() if isinstance(value, datetime) else value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


class Universe:
    def __init__(self, settings=None, names=None):
        self.settings = settings or {}
        self.names = None
        self.rejected = Counter()
        if self.settings.get('exclude_st'):
            if names is None:
                from quantstone_sdk import QuantStoneClient
                client = QuantStoneClient(os.environ.get('QUANTSTONE_API_URL', 'http://127.0.0.1:8000/api/v1'))
                names = client.read('tushare.cn.stock.namechange').to_pylist()
            self.names = defaultdict(list)
            for row in names:
                if row.get('start_date') and row.get('name'):
                    self.names[row['ts_code']].append((day(row['start_date']), day(row['end_date']) if row.get('end_date') else None, row['name']))
            for records in self.names.values():
                records.sort(key=lambda r:r[0], reverse=True)

    def allows(self, symbol, at):
        if self.settings.get('exclude_bj') and symbol.upper().endswith('.BJ'):
            reason = '北交所'
        elif self.names is not None:
            current = day(at)
            name = next((name for start,end,name in self.names.get(symbol, ()) if start <= current and (end is None or current <= end)), None)
            if name is None:
                reason = '历史名称缺失'
            elif name.upper().strip().startswith(('ST', '*ST', 'S*ST', 'SST')):
                reason = 'ST/*ST'
            else:
                return True
        else:
            return True
        self.rejected[reason] += 1
        return False

    def report(self, context):
        if self.rejected:
            context.log('股票池筛选：' + '；'.join(f'排除{k} {v:,}条' for k,v in self.rejected.items()))
        if self.rejected['历史名称缺失']:
            context.warn(f"股票池筛选：{self.rejected['历史名称缺失']:,}条记录缺少当日历史名称，已跳过；未使用当前名称判断历史ST状态。")


def filter_output(path, config, universe):
    import pyarrow as pa
    import pyarrow.parquet as pq
    if not any(universe.settings.values()):
        return
    source = path/'output.parquet'
    if not source.exists():
        return
    parquet = pq.ParquetFile(source)
    temp = path/'filtered.parquet'
    with pq.ParquetWriter(temp, parquet.schema_arrow) as writer:
        for batch in parquet.iter_batches(batch_size=10000):
            rows = []
            for row in batch.to_pylist():
                stamp = datetime.fromisoformat(str(row['as_of']))
                if stamp.utcoffset() is None:
                    raise ValueError('因子时间必须包含时区')
                if universe.allows(row['symbol'], stamp.astimezone(ZoneInfo('Asia/Shanghai')).date()):
                    rows.append(row)
            writer.write_table(pa.Table.from_pylist(rows, schema=parquet.schema_arrow))
    temp.replace(source)
