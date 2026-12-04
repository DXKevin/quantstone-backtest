"""Rust cross-sectional statistics; label policies stay in detection.py for now."""
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import pyarrow as pa

from . import native_data


@lru_cache(maxsize=8)
def _capable(binary, mtime_ns, size, capability='statistics_v1'):
    check = subprocess.run([binary, '--capabilities'], capture_output=True, text=True)
    if check.returncode:
        return False  # Older preparation-only installations remain usable.
    return capability in check.stdout.split()


def executable():
    mode = os.environ.get('QUANTSTONE_FACTOR_STATS_BACKEND', 'auto')
    if mode not in {'auto', 'python', 'rust'}:
        raise RuntimeError('QUANTSTONE_FACTOR_STATS_BACKEND 须为 auto/python/rust')
    if mode == 'python':
        return None
    binary = native_data.executable()
    if binary:
        stat = Path(binary).stat()
        if _capable(binary, stat.st_mtime_ns, stat.st_size):
            return binary
    if mode == 'rust':
        raise RuntimeError('Rust 因子统计程序尚未安装，请重新运行 build_factor_engine.py')
    return None


def calculate_statistics(binary, sections, calendar, location, horizon, groups, label_return, progress):
    excluded_horizon = excluded_prices = 0
    days = []
    schema = pa.schema([('symbol', pa.string()), ('value', pa.float64()), ('future', pa.float64())])
    with TemporaryDirectory(prefix='qs-factor-statistics-') as temporary:
        directory = Path(temporary)
        with pa.OSFile(str(directory/'sections.arrow'), 'wb') as sink:
            with pa.ipc.new_file(sink, schema) as writer:
                for count, day in enumerate(sorted(sections), 1):
                    if count == 1 or count % 20 == 0 or count == len(sections):
                        progress('准备统计收益标签', count, len(sections))
                    position = location.get(day)
                    if position is None or position+1 >= len(calendar):
                        continue
                    if position+horizon >= len(calendar):
                        excluded_horizon += len(sections[day])
                        continue
                    end = calendar[position+horizon]
                    rows = sections[day]
                    futures = [label_return(symbol, day, end) for symbol, _ in rows]
                    excluded_prices += sum(v is None for v in futures)
                    days.append(str(day))
                    writer.write_batch(pa.RecordBatch.from_arrays([
                        pa.array([s for s, _ in rows], type=pa.string()),
                        pa.array([v for _, v in rows], type=pa.float64()),
                        pa.array(futures, type=pa.float64()),
                    ], schema=schema))
        (directory/'statistics.json').write_text(json.dumps(dict(protocol=1, groups=groups, days=days)), encoding='utf-8')
        # Read progress as the child runs. Stderr is a file so neither pipe can fill.
        with (directory/'stderr.log').open('w+', encoding='utf-8') as errors:
            with subprocess.Popen([binary, '--statistics', str(directory)], stdout=subprocess.PIPE,
                                  stderr=errors, text=True) as process:
                try:
                    for line in process.stdout:
                        event = json.loads(line)
                        progress('计算 Rank IC 与分组统计（Rust）', event['completed'], event['total'])
                except BaseException:
                    process.kill()
                    process.wait()
                    raise
                code = process.wait()
            if code:
                errors.seek(0)
                raise RuntimeError('Rust 因子统计失败：'+errors.read()[-2000:])
        result = json.loads((directory/'statistics-result.json').read_text())
    if not result['ic']:
        raise ValueError(f'没有可计算的未来{horizon}日 Rank IC；请扩大因子区间并确认后续行情已更新')
    result.update(excluded_horizon=excluded_horizon, excluded_prices=excluded_prices)
    return result
