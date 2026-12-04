from pathlib import Path
from functools import lru_cache
from datetime import date, datetime, timezone
import os
import sqlite3
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from .models import DetectionInput, FactorInput, FactorRename, FolderCreate, FolderRename, RunInput
from .storage import read
from .analysis import describe
from .detection import calculate
from .return_labels import LABELS, eligible, entry_offset, price_maps


router = APIRouter()


def invoke(fn, *args):
    try:
        return fn(*args)
    except KeyError as exc:
        raise HTTPException(404, '因子或研究任务不存在') from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get('/factors')
@router.get('/factors/library')
@router.get('/factors/reviews')
@router.get('/factors/{identifier}')
def page():
    return FileResponse(Path(__file__).parent / 'static/index.html', headers={'Cache-Control': 'no-cache'})


@router.get('/api/factor-tasks')
def running_tasks(request: Request):
    return request.app.state.factors.running_tasks()


@router.get('/api/factors')
def list_factors(request: Request):
    return request.app.state.factors.list()


@router.post('/api/factors', status_code=201)
def create(data: FactorInput, request: Request):
    return invoke(request.app.state.factors.save, data)


@router.get('/api/factors/{identifier}')
def get(identifier: str, request: Request):
    return invoke(request.app.state.factors.get, identifier)


@router.put('/api/factors/{identifier}')
def save(identifier: str, data: FactorInput, request: Request):
    return invoke(request.app.state.factors.save, data, identifier)


@router.delete('/api/factors/{identifier}')
def delete_factor(identifier: str, request: Request):
    return invoke(request.app.state.factors.delete, identifier)


@router.put('/api/factors/{identifier}/detection-defaults')
def save_detection_defaults(identifier: str, data: DetectionInput, request: Request):
    return invoke(request.app.state.factors.save_detection_defaults, identifier, data)


@router.post('/api/factors/{identifier}/compile')
def compile_factor(identifier: str, request: Request):
    return invoke(request.app.state.factors.compile, identifier)


@router.get('/api/factor-folders')
def factor_folders(request: Request):
    return request.app.state.factors.folders()


@router.post('/api/factor-folders', status_code=201)
def create_factor_folder(data: FolderCreate, request: Request):
    return invoke(request.app.state.factors.create_folder, data.name)


@router.post('/api/factor-folders/rename')
def rename_folder(data: FolderRename, request: Request):
    return invoke(request.app.state.factors.rename_folder, data.current, data.replacement)


@router.patch('/api/factors/{identifier}/name')
def rename_factor(identifier: str, data: FactorRename, request: Request):
    return invoke(request.app.state.factors.rename, identifier, data.name)


@router.post('/api/factors/{identifier}/copy', status_code=201)
def copy_factor(identifier: str, request: Request):
    return invoke(request.app.state.factors.duplicate, identifier)


@router.get('/api/factors/{identifier}/runs')
def history(identifier: str, request: Request):
    return invoke(request.app.state.factors.history, identifier)


@router.post('/api/factors/{identifier}/runs', status_code=202)
def run(identifier: str, data: RunInput, request: Request):
    return invoke(request.app.state.factors.run, identifier, data)


@router.get('/api/factor-runs/{identifier}')
def detail(identifier: str, request: Request):
    return invoke(request.app.state.factors.detail, identifier)


@router.post('/api/factor-runs/{identifier}/cancel')
def cancel(identifier: str, request: Request):
    return invoke(request.app.state.factors.cancel, identifier)


def completed(request, identifier):
    manager = request.app.state.factors
    path = invoke(manager.path, manager.runs, identifier)
    if read(path / 'run.json')['status'] != 'completed':
        raise HTTPException(409, '计算与校验完成后可查看结果')
    return path


@router.get('/api/factor-runs/{identifier}/values')
def values(identifier: str, request: Request, day: str = '', symbol: str = '', page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    path = completed(request, identifier)
    filters, args = [], []
    for key, value in [('day', day), ('symbol', symbol)]:
        if value:
            filters.append("instr(lower(symbol || ' ' || COALESCE(name,'')), lower(?)) > 0" if key == 'symbol' else key+'=?')
            args.append(value)
    where = (' WHERE '+' AND '.join(filters)) if filters else ''
    with sqlite3.connect(path / 'results.sqlite') as db:
        db.row_factory = sqlite3.Row
        total = db.execute('SELECT COUNT(*) FROM values_table'+where, args).fetchone()[0]
        rows = db.execute('SELECT * FROM values_table'+where+' ORDER BY day,symbol,as_of LIMIT ? OFFSET ?',
                          [*args, page_size, (page-1)*page_size]).fetchall()
    return dict(total=total, items=[dict(r) for r in rows])


@router.get('/api/factor-runs/{identifier}/download')
def download(identifier: str, request: Request):
    path = completed(request, identifier)
    return FileResponse(path / 'output.parquet', filename=f'factor-{identifier}.parquet')


@lru_cache(maxsize=16)
def section_dates(database, revision):
    with sqlite3.connect(database) as db:
        return [r[0] for r in db.execute('SELECT DISTINCT day FROM values_table ORDER BY day')]


@lru_cache(maxsize=16)
def section_snapshot(database, revision, day):
    # Completed runs are immutable. Cache statistics and sorted rows across pages.
    with sqlite3.connect(database) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(r) for r in db.execute('SELECT * FROM values_table WHERE day=?', (day,))]
    snapshots = {}
    for stamp in sorted({r['as_of'] for r in rows}):
        selected = [r for r in rows if r['as_of'] == stamp]
        summary = describe(selected)
        ordered = {order: sorted(selected, key=lambda r: (r['value'] is None,
                   (r['value'] or 0) * (-1 if order == 'desc' else 1), r['symbol']))
                   for order in ('asc', 'desc')}
        snapshots[stamp] = summary, ordered
    return snapshots


@router.get('/api/factor-runs/{identifier}/cross-section')
def cross_section(identifier: str, request: Request, day: str = '', as_of: str = '',
                  symbol: str = '', order: Literal['asc', 'desc'] = 'desc',
                  page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    database = completed(request, identifier) / 'results.sqlite'
    stat = database.stat()
    revision = (stat.st_mtime_ns, stat.st_size)
    dates = section_dates(str(database), revision)
    day = day or dates[-1]
    if day not in dates:
        raise HTTPException(422, '所选日期没有因子观测')
    snapshots = section_snapshot(str(database), revision, day)
    times = list(snapshots)
    as_of = as_of or times[-1]
    if as_of not in snapshots:
        raise HTTPException(422, '所选时间没有因子观测')
    summary, ordered = snapshots[as_of]
    rows = ordered[order]
    if symbol:
        rows = [r for r in rows if symbol.lower() in (r['symbol']+' '+r.get('name', '')).lower()]
    return dict(day=day, as_of=as_of, dates=dates, times=times, summary=summary,
                total=len(rows), items=rows[(page-1)*page_size:page*page_size])


def calculate_detection(path, horizon, groups, progress=None, return_label='close_close', schedule=None, scope=None, price_limits=True):
    """Evaluate one immutable factor run against later adjusted-close returns."""
    try:
        from quantstone_sdk import QuantStoneClient
    except ImportError as exc:
        raise HTTPException(503, '未安装 QuantStone Data SDK，无法读取未来收益标签') from exc
    from .models import TradingSchedule, DetectionScope
    from datetime import time
    from zoneinfo import ZoneInfo
    schedule = TradingSchedule.model_validate(schedule) if schedule else None
    scope = DetectionScope.model_validate(scope or {})
    offset = schedule.entry_day if schedule else entry_offset(return_label)
    if schedule:
        horizon = schedule.entry_day + schedule.holding_days
    progress = progress or (lambda *args: None)
    progress('读取交易日历与因子值')
    client = QuantStoneClient(os.environ.get('QUANTSTONE_API_URL', 'http://127.0.0.1:5173/api/v1'))
    from contextlib import ExitStack
    from tempfile import TemporaryDirectory
    resources = ExitStack()
    try:
        calendar_rows = client.read('tushare.cn.stock.trade_cal', exchange='SSE').to_pylist()
        coverage = client.coverage('tushare.cn.stock.daily')
        last_available = date.fromisoformat(coverage['last_partition'])
        calendar = sorted(row['cal_date'] for row in calendar_rows if row['is_open'] and row['cal_date'] <= last_available)
        with sqlite3.connect(path / 'results.sqlite') as db:
            # A daily detector uses the last observation timestamp of each day.
            factors = db.execute('''SELECT v.day,v.symbol,v.value,v.available_at FROM values_table v
                JOIN (SELECT day,MAX(as_of) AS as_of FROM values_table GROUP BY day) x
                ON v.day=x.day AND v.as_of=x.as_of WHERE v.value IS NOT NULL
                ORDER BY v.day,v.symbol''').fetchall()
        source_symbols = {row[1] for row in factors}
        excluded_scope = 0
        if scope.mode == 'symbols':
            allowed_symbols = set(scope.symbols)
            selected = [row for row in factors if row[1] in allowed_symbols]
            excluded_scope = len(factors) - len(selected)
            factors = selected
            if not factors:
                raise ValueError('所选检测范围没有已计算的有效因子值；检测不能增加原计算未覆盖的股票')
        factor_days = sorted({date.fromisoformat(row[0]) for row in factors})
        if not factor_days:
            raise ValueError('因子结果没有有效截面')
        positions = {day:i for i,day in enumerate(calendar)}
        excluded_availability = 0
        selected = []
        for signal, symbol, value, available in factors:
            position = positions.get(date.fromisoformat(signal))
            if position is None or position+offset>=len(calendar):
                continue
            if schedule:
                stamp = datetime.fromisoformat(available)
                if stamp.utcoffset() is None:
                    raise ValueError('因子可用时间必须包含时区')
                allowed = stamp <= datetime.combine(calendar[position+offset],time.fromisoformat('09:30' if schedule.entry_time=='vwap' else schedule.entry_time),ZoneInfo('Asia/Shanghai'))
            else:
                allowed = eligible(available, calendar[position+offset], return_label)
            if allowed:
                selected.append((signal,symbol,value))
            else:
                excluded_availability += 1
        factors = selected
        if not factors:
            raise ValueError('没有在所选买入时点前可用的因子值，请更换收益口径')
        required_end = max((calendar[min(len(calendar)-1, positions[day]+horizon)]
                            for day in factor_days if day in positions), default=factor_days[-1])
        progress('读取日线与复权因子')
        daily = client.read('tushare.cn.stock.daily', start=factor_days[0], end=required_end)
        adjustment = client.read('tushare.cn.stock.adj_factor', start=factor_days[0], end=required_end)
        from . import native_data
        native_binary = native_data.executable() if native_data.supported(schedule, daily, adjustment) else None
        prepared = None
        engine_path = None
        if native_binary:
            import pyarrow as pa
            progress('读取涨跌停价格')
            limits_table = client.read('tushare.cn.stock.stk_limit', start=factor_days[0], end=required_end) if price_limits else pa.table({})
            from . import native_engine
            if native_engine.executable():
                engine_path = Path(resources.enter_context(TemporaryDirectory(prefix='qs-detection-market-')))/'prepared.arrow'
            prepared = native_data.prepare(native_binary, daily, adjustment, limits_table, schedule,
                                           {r[1] for r in factors}, progress, engine_path=engine_path)
            maps = {'close': prepared['close']}
            daily_keys, limit_keys = prepared['daily_keys'], prepared['limit_keys']
            entries, exits = prepared['entries'], prepared['exits']
            buy_blocks, sell_blocks = prepared['buys'], prepared['sells']
        else:
            daily_rows = daily.to_pylist()
            daily_keys = {(r['ts_code'],r['trade_date']) for r in daily_rows}
            adjustment_rows = adjustment.to_pylist()
            maps = price_maps(daily_rows, adjustment_rows)
            from .return_labels import trading_constraints
            progress('读取涨跌停价格')
            limits = client.read('tushare.cn.stock.stk_limit', start=factor_days[0], end=required_end).to_pylist() if price_limits else []
            buy_blocks, sell_blocks = trading_constraints(daily_rows, limits, return_label)
            limit_keys = {(r['ts_code'],r['trade_date']) for r in limits
                          if r.get('up_limit') is not None and r.get('down_limit') is not None}
        basic = client.read('tushare.cn.stock.stock_basic').to_pylist()
        delistings = {r['ts_code']:date.fromisoformat(str(r['delist_date'])[:10])
                      for r in basic if r.get('delist_date')}
        names = {r['ts_code']:r.get('name','') for r in basic}
        suspensions, suspension_conflicts = set(), []
        from .market_status import resolve_suspensions
        suspensions, suspension_conflicts = resolve_suspensions(
            client.read('tushare.cn.stock.suspend_d', start=factor_days[0], end=required_end).to_pylist(),
            daily_keys, {r[1] for r in factors})
        if prepared is None:
            entries = maps['close' if return_label=='close_close' else 'open']
            exits = maps['vwap' if return_label=='open_vwap' else 'close']
            if schedule:
                from .schedule_data import execution_prices
                entries,exits,buy_blocks,sell_blocks = execution_prices(client,daily_rows,adjustment_rows,limits,schedule,
                    factor_days[0],required_end,{r[1] for r in factors},progress)
        if not price_limits:
            buy_blocks, sell_blocks = {}, {}
        result = calculate(factors, calendar, maps['close'], horizon=horizon, groups=groups, progress=progress,
                           return_label=return_label, entry_prices=entries, exit_prices=exits,
                           suspensions=suspensions, delistings=delistings, buy_blocks=buy_blocks, sell_blocks=sell_blocks,
                           schedule=schedule, native_prepared=engine_path)
        if prepared is not None:
            result['data_preparation'] = prepared['timing']
        symbols = {r[1] for r in factors}
        result['price_limit_warnings'] = [dict(symbol=s,date=str(d),reason='涨跌停价记录不完整，本日未应用对应涨跌停成交限制')
                                          for s,d in sorted(daily_keys-limit_keys) if s in symbols] if price_limits else []
        for event in result.get('delisting_writeoffs',[]):
            event['name'] = names.get(event['symbol'],'')
        result['suspension_conflicts'] = suspension_conflicts
        result['excluded_availability'] = excluded_availability
        result['scope'] = scope.model_dump()
        result['excluded_scope'] = excluded_scope
        result['scope_unavailable_symbols'] = sorted(set(scope.symbols)-source_symbols)
        result['price_limits'] = price_limits
        result['calculation_universe'] = read(path / 'config.json').get('universe') if (path / 'config.json').exists() else None
        if not price_limits:
            result['trading_constraint_policy'] = 'suspension_cash_only'

    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(503, f'未来收益数据读取失败：{exc}') from exc
    finally:
        resources.close()
    result.update(generated_at=datetime.now(timezone.utc).isoformat(),
                  label=schedule.label if schedule else LABELS[return_label], price_coverage_end=str(last_available))
    return result


@router.get('/api/factor-runs/{identifier}/detections')
def detection_history(identifier: str, request: Request):
    return invoke(request.app.state.factors.detection_history, identifier)


@router.get('/api/factor-detections/{identifier}')
def detection_detail(identifier: str, request: Request):
    return invoke(request.app.state.factors.detection_detail, identifier)


@router.post('/api/factor-runs/{identifier}/detections', status_code=202)
def create_detection(identifier: str, data: DetectionInput, request: Request):
    completed(request, identifier)
    return invoke(request.app.state.factors.start_detection, identifier, data)


@router.get('/api/factor-runs/{identifier}/detection')
def detection(identifier: str, request: Request,
              horizon: int = Query(20, ge=1, le=252),
              groups: int = Query(10, ge=2, le=20), refresh: bool = False):
    """Compatibility endpoint: return the latest matching record or create one."""
    manager = request.app.state.factors
    completed(request, identifier)
    if not refresh:
        for record in manager.detection_history(identifier):
            if not record.get('schedule') and record.get('scope', {}).get('mode', 'all') == 'all' and record.get('price_limits', True) and (record['horizon'], record['groups'], record['status'], record.get('return_label','close_close')) == (horizon, groups, 'completed', 'close_close'):
                return manager.detection_detail(record['id'])['result']
    detail = create_detection(identifier, DetectionInput(horizon=horizon, groups=groups), request)
    return JSONResponse(detail, status_code=202)


@router.get('/api/factor-runs/{identifier}/snapshot')
def snapshot_info(identifier: str, request: Request):
    return invoke(request.app.state.factors.snapshot, identifier)


@router.get('/api/factor-runs/{identifier}/snapshot/file')
def snapshot_file(identifier: str, request: Request, path: str):
    return {'content': invoke(request.app.state.factors.snapshot_file, identifier, path)}


@router.post('/api/factor-runs/{identifier}/snapshot/copy', status_code=201)
def snapshot_copy(identifier: str, request: Request):
    return invoke(request.app.state.factors.copy_snapshot, identifier)


@router.get('/api/factor-runs/{identifier}/snapshot/download')
def snapshot_download(identifier: str, request: Request):
    import tempfile
    from starlette.background import BackgroundTask
    from .snapshot import archive
    path = invoke(request.app.state.factors.path, request.app.state.factors.runs, identifier)
    with tempfile.NamedTemporaryFile(suffix='.zip', delete=False) as stream:
        destination = Path(stream.name)
    try:
        archive(path, destination)
    except Exception:
        destination.unlink(missing_ok=True)
        raise
    return FileResponse(destination, filename=f'factor-{identifier}-source.zip', background=BackgroundTask(destination.unlink, missing_ok=True))
