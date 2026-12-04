"""Optional Rust/Arrow preparation, with the existing Python execution model.

No row dictionaries cross the native boundary. A missing executable keeps portable
installations on Python; a selected native executable failing is an explicit error.
"""
from datetime import date
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import pyarrow as pa
import pyarrow.compute as pc


def executable():
    mode = os.environ.get('QUANTSTONE_FACTOR_DATA_BACKEND', 'auto')
    if mode not in {'auto', 'python', 'rust'}:
        raise RuntimeError('QUANTSTONE_FACTOR_DATA_BACKEND 须为 auto/python/rust')
    if mode == 'python':
        return None
    key = ('QUANTSTONE_FACTOR_ENGINE_BINARY' if os.environ.get('QUANTSTONE_FACTOR_ENGINE_BINARY')
           else 'QUANTSTONE_FACTOR_DATA_BINARY')
    configured = os.environ.get(key)
    if configured:
        path = Path(configured)
        if not path.is_file() or not os.access(path, os.X_OK):
            raise RuntimeError(f'{key} 不存在或不可执行')
        return str(path.resolve())
    names = ('quantstone-factor-engine', 'quantstone-factor-data')
    for name in names:
        installed = Path(sys.prefix) / 'bin' / name
        if installed.is_file() and os.access(installed, os.X_OK):
            return str(installed)
    found = next((path for name in names if (path := shutil.which(name))), None)
    if mode == 'rust' and not found:
        raise RuntimeError('Rust 行情准备程序尚未安装')
    return found


def supported(schedule, *tables):
    return (schedule is not None and
            schedule.entry_time in {'09:30', '15:00', 'vwap'} and
            schedule.exit_time in {'09:30', '15:00', 'vwap'} and
            all(isinstance(table, pa.Table) for table in tables))


def _write(path, table, fields):
    # Projection avoids writing unused data; normalize contract dates and numerics.
    arrays = []
    for name, dtype in fields:
        if name in table.column_names:
            arrays.append(pc.cast(table[name], dtype))
        else:
            if name in {'ts_code', 'trade_date'} and table.num_rows:
                raise ValueError(f'行情缺少主键字段 {name}')
            arrays.append(pa.nulls(table.num_rows, type=dtype))
    schema = pa.schema(fields)
    with pa.OSFile(str(path), 'wb') as sink:
        with pa.ipc.new_file(sink, schema) as writer:
            writer.write_table(pa.Table.from_arrays(arrays, schema=schema), max_chunksize=65536)


def _primitive_list(column):
    # Arrow primitive buffers are contiguous; avoid Python Arrow scalar wrappers.
    if pa.types.is_float64(column.type):
        column = pc.fill_null(column, float('nan'))
        format_code, width = 'd', 8
    elif pa.types.is_boolean(column.type):
        column = pc.cast(column, pa.uint8())
        format_code, width = 'B', 1
    else:
        column = pc.cast(column, pa.int32())
        format_code, width = 'i', 4
    buffer = column.buffers()[1]
    if not len(column):
        return []
    return memoryview(buffer)[column.offset*width:(column.offset+len(column))*width].cast(format_code).tolist()


def prepare(binary, daily, adjustments, limits, schedule, symbols, progress, *, engine_path=None):
    started = time.perf_counter()
    keys = [('ts_code', pa.string()), ('trade_date', pa.string())]
    number = pa.float64()
    with TemporaryDirectory(prefix='qs-factor-data-') as temporary:
        directory = Path(temporary)
        progress('整理行情列（Rust）')
        _write(directory/'daily.arrow', daily, keys+[(k, number) for k in ('open', 'close', 'high', 'vol', 'amount')])
        _write(directory/'adjustments.arrow', adjustments, keys+[('adj_factor', number)])
        _write(directory/'limits.arrow', limits, keys+[(k, number) for k in ('up_limit', 'down_limit')])
        (directory/'config.json').write_text(json.dumps(dict(protocol=1, symbols=sorted(symbols),
            entry_time=schedule.entry_time, exit_time=schedule.exit_time)), encoding='utf-8')
        written = time.perf_counter()
        progress('构建价格与成交限制（Rust）')
        completed = subprocess.run([binary, str(directory)], capture_output=True, text=True)
        if completed.returncode:
            raise RuntimeError('Rust 行情准备失败：'+completed.stderr.strip()[-2000:])
        computed = time.perf_counter()
        progress('载入行情状态索引' if engine_path is not None else '载入检测价格索引')
        close, entries, exits, buys, sells = {}, {}, {}, {}, {}
        daily_keys, limit_keys, dates = set(), set(), {}
        with pa.memory_map(str(directory/'prepared.arrow'), 'r') as source:
            reader = pa.ipc.open_file(source)
            for i in range(reader.num_record_batches):
                batch = reader.get_batch(i)
                # Decode repeated keys once per batch, and numeric buffers in C.
                # Arrow scalar-by-scalar to_pylist is expensive for millions of rows.
                symbol_column = pc.dictionary_encode(batch.column(0))
                day_column = pc.dictionary_encode(batch.column(1))
                symbols_by_id = symbol_column.dictionary.to_pylist()
                days_by_id = day_column.dictionary.to_pylist()
                for day in days_by_id:
                    if day not in dates:
                        dates[day] = date.fromisoformat(day)
                day_objects = [dates[day] for day in days_by_id]
                columns = [_primitive_list(symbol_column.indices), _primitive_list(day_column.indices)]
                if engine_path is not None:
                    columns.append(_primitive_list(batch.column(7)))
                    for symbol, day, complete in zip(*columns):
                        key = (symbols_by_id[symbol], day_objects[day])
                        daily_keys.add(key)
                        if complete: limit_keys.add(key)
                else:
                    columns.extend(_primitive_list(col) for col in batch.columns[2:])
                    for symbol, day, c, entry, exit, buy, sell, complete in zip(*columns):
                        key = (symbols_by_id[symbol], day_objects[day])
                        daily_keys.add(key)
                        if complete: limit_keys.add(key)
                        if not math.isnan(c): close[key] = c
                        if not math.isnan(entry): entries[key] = entry
                        if not math.isnan(exit): exits[key] = exit
                        if buy: buys[key] = '买入时点涨停，跳过并保留现金'
                        if sell: sells[key] = '退出时段跌停，保留持仓并延期卖出'
        if engine_path is not None:
            os.replace(directory/'prepared.arrow', engine_path)
        finished = time.perf_counter()
    return dict(close=close, entries=entries, exits=exits, buys=buys, sells=sells,
        daily_keys=daily_keys, limit_keys=limit_keys,
        timing=dict(engine='rust', arrow_write_seconds=written-started,
                    native_seconds=computed-written, index_load_seconds=finished-computed,
                    total_seconds=finished-started))
