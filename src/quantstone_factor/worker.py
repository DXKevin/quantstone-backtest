"""Private compute protocol v1: job.json -> output.parquet, progress and logs."""
from datetime import date, datetime
import importlib.util
import math
from pathlib import Path
import sqlite3
import subprocess
import sys
import traceback
from zoneinfo import ZoneInfo

from .storage import read, write
from .universe import Universe, filter_output


class Context:
    def __init__(self, path, config, universe=None):
        self.path = path
        self.start, self.end = date.fromisoformat(config['start']), date.fromisoformat(config['end'])
        self.params = config['params']
        self.universe = universe
        self.writer = None
        self.count = 0

    def allows(self, symbol, day):
        return self.universe.allows(symbol, day) if self.universe else True

    def log(self, message):
        print(str(message), flush=True)

    def warn(self, message):
        with (self.path / 'warning.log').open('a', encoding='utf-8') as stream:
            stream.write(str(message) + '\n')

    def progress(self, completed, total=None, message=''):
        write(self.path / 'progress.json', dict(stage='computing', completed=completed, total=total, message=message, rows=self.count))

    def emit(self, rows):
        import pyarrow as pa
        import pyarrow.parquet as pq
        rows = list(rows)
        if not rows:
            return
        # Raw strings retain original timezone information for strict validation.
        normalized = [dict(symbol=str(r['symbol']), name=str(r.get('name') or ''), as_of=str(r['as_of']), available_at=str(r['available_at']),
                           value=None if r['value'] is None else float(r['value'])) for r in rows]
        schema = pa.schema([('symbol', pa.string()), ('name', pa.string()), ('as_of', pa.string()), ('available_at', pa.string()), ('value', pa.float64())])
        table = pa.Table.from_pylist(normalized, schema=schema)
        if self.writer is None:
            self.writer = pq.ParquetWriter(self.path / 'output.parquet', schema)
        self.writer.write_table(table)
        self.count += len(rows)
        self.progress(self.count, message=f'已输出 {self.count} 条因子值')

    def close(self):
        if self.writer:
            self.writer.close()


def validate(path, config):
    import pyarrow.parquet as pq
    source = path / 'output.parquet'
    if not source.is_file():
        raise ValueError('没有输出因子数据，请调用 context.emit 或生成 output.parquet')
    parquet = pq.ParquetFile(source)
    columns = ['symbol', 'as_of', 'available_at', 'value']
    if not set(columns).issubset(parquet.schema_arrow.names):
        raise ValueError('因子结果必须包含 symbol、as_of、available_at、value')
    if 'name' in parquet.schema_arrow.names:
        columns.append('name')
    start, end = date.fromisoformat(config['start']), date.fromisoformat(config['end'])
    count = missing = 0
    mean = m2 = 0.0
    low = high = None
    with sqlite3.connect(path / 'results.sqlite') as db:
        db.execute('CREATE TABLE values_table(symbol TEXT, as_of TEXT, available_at TEXT, day TEXT, value REAL, name TEXT, UNIQUE(symbol,as_of))')
        db.execute('CREATE INDEX values_day ON values_table(day,symbol)')
        for batch in parquet.iter_batches(batch_size=10000, columns=columns):
            output = []
            for row in batch.to_pylist():
                symbol = row['symbol']
                if not isinstance(symbol, str) or not symbol.strip() or symbol != symbol.strip():
                    raise ValueError('股票代码不能为空或包含首尾空白')
                as_of, available = (datetime.fromisoformat(str(row[k])) for k in ['as_of', 'available_at'])
                if as_of.utcoffset() is None or available.utcoffset() is None:
                    raise ValueError('因子时间必须包含时区')
                if available < as_of:
                    raise ValueError('available_at 不能早于 as_of')
                day = as_of.astimezone(ZoneInfo('Asia/Shanghai')).date()
                if not start <= day <= end:
                    raise ValueError(f'因子观测日期 {day} 超出研究区间')
                value = row['value']
                if value is not None:
                    value = float(value)
                    if not math.isfinite(value):
                        raise ValueError('因子值不能是 NaN 或无穷值，缺失请使用 null')
                    n = count - missing + 1
                    delta = value - mean
                    mean += delta / n
                    m2 += delta * (value - mean)
                    low = value if low is None else min(low, value)
                    high = value if high is None else max(high, value)
                else:
                    missing += 1
                count += 1
                output.append((symbol, as_of.astimezone(ZoneInfo('UTC')).isoformat(),
                               available.astimezone(ZoneInfo('UTC')).isoformat(), str(day), value, str(row.get('name') or '')))
            try:
                db.executemany('INSERT INTO values_table VALUES (?,?,?,?,?,?)', output)
            except sqlite3.IntegrityError as exc:
                raise ValueError('同一股票与观测时点存在重复因子值') from exc
            write(path / 'progress.json', dict(stage='validating', completed=count, total=parquet.metadata.num_rows))
        if not count:
            raise ValueError('研究区间内没有因子记录')
        symbols, days = db.execute('SELECT COUNT(DISTINCT symbol),COUNT(DISTINCT day) FROM values_table').fetchone()
        daily = [dict(date=d, rows=n, valid=valid, mean=avg) for d,n,valid,avg in db.execute(
            'SELECT day,COUNT(*),COUNT(value),AVG(value) FROM values_table GROUP BY day ORDER BY day')]
        bins = []
        if low is not None:
            width = (high - low) / 20 if high != low else 1
            bins = [dict(lower=low+i*width, upper=low+(i+1)*width, count=0) for i in range(20 if high!=low else 1)]
            for value, in db.execute('SELECT value FROM values_table WHERE value IS NOT NULL'):
                bins[min(len(bins)-1,int((value-low)/width))]['count'] += 1
        db.commit()
    valid = count-missing
    write(path / 'summary.json', dict(rows=count, symbols=symbols, days=days, missing=missing,
          valid_ratio=valid/count, mean=mean if valid else None, std=(max(0,m2/valid))**.5 if valid else None,
          min=low, max=high, daily=daily, distribution=bins))
    write(path / 'progress.json', dict(stage='completed', completed=count, total=count))
    if missing:
        with (path / 'warning.log').open('a', encoding='utf-8') as stream:
            stream.write(f'{missing} 条记录为缺失值，统计分布时排除。有效值占比不是股票池覆盖率。\n')


def run(path):
    config = read(path / 'config.json')
    write(path / 'progress.json', dict(stage='computing', completed=0, total=None))
    universe = Universe(config.get('universe'))
    if config['runtime'] == 'python':
        sys.path.insert(0, str(path / 'source'))
        spec = importlib.util.spec_from_file_location('factor_program', path / 'source/factor.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        context = Context(path, config, universe)
        try:
            module.compute(context)
        finally:
            context.close()
    else:
        job = {k: config[k] for k in ['protocol', 'start', 'end', 'params']}
        job['universe'] = config.get('universe', {})
        job.update(output_path=str(path / 'output.parquet'), progress_path=str(path / 'progress.json'), warning_path=str(path / 'warning.log'))
        write(path / 'job.json', job)
        # No shell and no intermediate Python copy of raw input datasets.
        subprocess.run([str(path / 'program'), str(path / 'job.json')], check=True)
    filter_output(path, config, universe)
    universe.report(Context(path, config))
    validate(path, config)


if __name__ == '__main__':
    try:
        run(Path(sys.argv[1]).resolve())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
