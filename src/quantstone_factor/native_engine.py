"""Scheduled Rust detection, with Python retained as a reference/portable backend."""
import json
import os
from itertools import chain
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import pyarrow as pa

from . import native_data
from .native_statistics import _capable


def executable():
    mode = os.environ.get('QUANTSTONE_FACTOR_ENGINE_BACKEND', 'auto')
    if mode not in {'auto', 'python', 'rust'}:
        raise RuntimeError('QUANTSTONE_FACTOR_ENGINE_BACKEND 须为 auto/python/rust')
    if mode == 'python' or (mode == 'auto' and os.environ.get('QUANTSTONE_FACTOR_STATS_BACKEND') == 'python'):
        return None
    binary = native_data.executable()
    if binary:
        stat = Path(binary).stat()
        if _capable(binary, stat.st_mtime_ns, stat.st_size, 'engine_v1'):
            return binary
    if mode == 'rust':
        raise RuntimeError('Rust 因子组合引擎尚未安装，请重新运行 build_factor_engine.py')
    return None


def _write_rows(path, schema, rows):
    with pa.OSFile(str(path), 'wb') as sink:
        with pa.ipc.new_file(sink, schema) as writer:
            columns = [[] for _ in schema]
            for row in rows:
                for col, value in zip(columns, row):
                    col.append(value)
                if len(columns[0]) == 65536:
                    writer.write_batch(pa.RecordBatch.from_arrays([pa.array(v, type=f.type) for v, f in zip(columns, schema)], schema=schema))
                    columns = [[] for _ in schema]
            if columns[0]:
                writer.write_batch(pa.RecordBatch.from_arrays([pa.array(v, type=f.type) for v, f in zip(columns, schema)], schema=schema))


def calculate_engine(binary, sections, calendar, prices, entries, exits, groups, schedule,
                     progress, suspensions, delistings, buy_blocks, sell_blocks, return_label, *, prepared_path=None):
    location = {day:i for i,day in enumerate(calendar)}
    first = min(location[d] for d in sections)
    end = min(len(calendar), max(location[d] for d in sections)+schedule.entry_day+schedule.holding_days+1)
    calendar = calendar[first:end]
    location = {day:i for i,day in enumerate(calendar)}
    symbols = sorted({s for rows in sections.values() for s,_ in rows})
    symbol_ids = {s:i for i,s in enumerate(symbols)}
    def keys(items):
        return ((symbol_ids[s],location[d]) for s,d in items if s in symbol_ids and d in location)
    def blocks(items):
        return [(symbol_ids[s],location[d],reason) for (s,d),reason in items.items() if s in symbol_ids and d in location]
    config = dict(protocol=1, symbols=symbols, calendar=list(map(str,calendar)), groups=groups,
                  schedule=schedule.model_dump(), return_label=return_label,
                  suspensions=list(keys(suspensions)), delistings={s:str(d) for s,d in delistings.items()},
                  buy_blocks=blocks(buy_blocks), sell_blocks=blocks(sell_blocks))
    with TemporaryDirectory(prefix='qs-factor-engine-') as temporary:
        directory = Path(temporary)
        progress('传入 Rust 检测数据')
        _write_rows(directory/'factors.arrow', pa.schema([('symbol',pa.int32()),('day',pa.int32()),('value',pa.float64())]),
                    ((symbol_ids[s],location[d],v) for d,rows in sections.items() for s,v in rows))
        if prepared_path is not None:
            config['prepared_path'] = str(Path(prepared_path).resolve())
        else:
            market_keys = chain(prices, (k for k in entries if k not in prices), (k for k in exits if k not in prices and k not in entries))
            _write_rows(directory/'market.arrow', pa.schema([('symbol',pa.int32()),('day',pa.int32()),
                        ('close',pa.float64()),('entry',pa.float64()),('exit',pa.float64())]),
                        ((symbol_ids[k[0]],location[k[1]],prices.get(k),entries.get(k),exits.get(k)) for k in market_keys if k[0] in symbol_ids and k[1] in location))
        (directory/'engine.json').write_text(json.dumps(config,ensure_ascii=False),encoding='utf-8')
        with (directory/'stderr.log').open('w+',encoding='utf-8') as errors:
            with subprocess.Popen([binary,'--engine',str(directory)], stdout=subprocess.PIPE,stderr=errors,text=True) as process:
                try:
                    for line in process.stdout:
                        event=json.loads(line)
                        progress(event['stage'],event['completed'],event['total'])
                except BaseException:
                    process.kill();process.wait();raise
                code=process.wait()
            if code:
                errors.seek(0);message=errors.read()[-2000:].strip()
                if message.startswith(('没有可计算的未来','没有完整的分组持有周期')):
                    raise ValueError(message)
                raise RuntimeError('Rust 因子检测失败：'+message)
        return json.loads((directory/'engine-result.json').read_text())
