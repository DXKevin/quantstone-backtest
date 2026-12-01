from pathlib import Path
import sqlite3

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from .models import FactorInput, RunInput
from .storage import read


router = APIRouter()


def invoke(fn, *args):
    try:
        return fn(*args)
    except KeyError as exc:
        raise HTTPException(404, '因子或研究任务不存在') from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get('/factors')
@router.get('/factors/{identifier}')
def page():
    return FileResponse(Path(__file__).parent / 'static/index.html', headers={'Cache-Control': 'no-cache'})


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
            filters.append(key+'=?')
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
