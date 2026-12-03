from contextlib import asynccontextmanager
import ast
from ipaddress import ip_address
import os
import re
from pathlib import Path
import socket

from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import JSONResponse, FileResponse, Response, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .config import RunConfig
from .example import EXAMPLE
from .excel_export import export_workbook
from .jobs import JobManager
from .simulations import SimulationCreate, SimulationManager, SimulationUpdate
from .strategies import FolderCreate, FolderRename, StrategyInput, StrategyStore, StrategyUpdate
from quantstone_factor.research import Research
from quantstone_factor.api import router as factor_router


class StrategyCompileRequest(BaseModel):
    strategy: str = Field(min_length=1, max_length=200_000)


def local_allowed_hosts(extra_hosts=None):
    """Return exact host names accepted in addition to private LAN addresses."""
    hosts = {"localhost", "testserver", socket.gethostname()}
    hosts.update(host.strip() for host in (extra_hosts or []) if host.strip())
    return sorted(hosts)


def host_name(value):
    value = value.strip()
    if value.startswith("["):
        closing = value.find("]")
        return value[1:closing] if closing > 0 else value
    name, separator, port = value.rpartition(":")
    return name if separator and port.isdigit() else value


def conditional_detail(request, manager, identifier):
    compact = request.query_params.get("view") == "summary"
    revision = manager.revision(identifier)
    if compact:
        revision = revision[:-1] + "-summary\""
    headers = {"ETag": revision, "Cache-Control": "private, no-cache"}
    if request.headers.get("if-none-match") == revision:
        return Response(status_code=304, headers=headers)
    return JSONResponse(manager.get(identifier, summary=compact), headers=headers)


def create_app(root=None, allowed_hosts=None, strategy_root=None, simulation_root=None, data_source=None):
    data_source = data_source or os.environ.get("QUANTSTONE_DATA_SOURCE", "sdk")
    if data_source not in {"demo", "sdk"}:
        raise ValueError("QUANTSTONE_DATA_SOURCE 必须为 demo 或 sdk")
    root = Path(root or os.environ.get("QUANTSTONE_BACKTEST_HOME", "var/runs"))
    strategy_root = Path(strategy_root or root.parent / "strategies")
    simulation_root = Path(simulation_root or root.parent / "simulations")
    accepted_hosts = {host.lower() for host in local_allowed_hosts(allowed_hosts)}

    @asynccontextmanager
    async def lifespan(app):
        app.state.jobs = JobManager(root, strategy_root=strategy_root)
        app.state.strategies = StrategyStore(strategy_root)
        app.state.factors = Research(root.parent)
        app.state.simulations = SimulationManager(
            simulation_root, app.state.jobs, data_source=data_source,
        )
        yield
        app.state.simulations.close()
        app.state.factors.close()
        app.state.jobs.close()

    app = FastAPI(title="QuantStone Research", lifespan=lifespan)
    app.include_router(factor_router)
    app.mount('/factor-assets', StaticFiles(directory=Path(__file__).parent.parent / 'quantstone_factor/static'), name='factor-assets')

    @app.middleware("http")
    async def local_write_guard(request: Request, call_next):
        host = host_name(request.headers.get("host", "")).lower()
        accepted = host in accepted_hosts
        if not accepted:
            try:
                address = ip_address(host)
                accepted = address.is_private or address.is_loopback or address.is_link_local
            except ValueError:
                accepted = False
        if not accepted:
            return JSONResponse(
                {"detail": "不允许的 Host；局域网域名请用 --allowed-host 添加"},
                status_code=400,
            )
        if request.method in {"POST", "PUT", "DELETE", "PATCH"}:
            if request.headers.get("x-quantstone-client") != "workbench":
                return JSONResponse({"detail": "写操作需要本地工作台请求头"}, status_code=403)
            origin = request.headers.get("origin")
            if origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
                return JSONResponse({"detail": "不允许跨站写操作"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        # This is a local research workbench: stale JS/CSS can leave new HTML unusable.
        # Always revalidate pages and static assets after a deployment or service restart.
        if request.url.path.endswith((".html", ".css", ".js")) or request.url.path in {"/", "/strategies"} or request.url.path.startswith("/strategies/"):
            response.headers["Cache-Control"] = "no-cache"
        # CodeMirror uses style-mod to inject its bundled theme and layout rules.
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"
        return response

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": "0.1.0"}

    @app.get("/api/example")
    def example():
        return {"strategy": EXAMPLE}

    @app.get("/api/environment")
    def environment():
        return {"data_source": data_source}

    @app.get("/")
    def home():
        return RedirectResponse("/strategies", status_code=307)

    @app.get("/strategies")
    def strategy_list_page():
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    @app.get("/strategies/{identifier}")
    def strategy_page(identifier: str, request: Request):
        try:
            request.app.state.strategies.get(identifier)
        except KeyError as exc:
            raise HTTPException(404, "策略不存在") from exc
        return FileResponse(Path(__file__).parent / "static" / "strategy.html")

    @app.get("/simulations")
    def simulation_page(id: str | None = None):
        if id:
            html = (Path(__file__).parent / "static" / "strategy.html").read_text()
            html = html.replace('class="strategy-page"', 'class="strategy-page simulation-report"')
            # Use the same report DOM and controller as backtests.
            html = re.sub(r'<script type="module" src="/editor.js[^>]*></script>', '', html)
            return HTMLResponse(html)
        return FileResponse(Path(__file__).parent / "static" / "simulations.html")

    @app.get("/api/strategies")
    def list_strategies(request: Request):
        strategies = request.app.state.strategies.list()
        runs = request.app.state.jobs.list()
        for strategy in strategies:
            related = [run for run in runs if run.get("strategy_id") == strategy["id"]]
            strategy["run_count"] = len(related)
            strategy["last_run"] = related[0] if related else None
            strategy.pop("code", None)
        return strategies

    @app.post("/api/strategies", status_code=201)
    def create_strategy(value: StrategyInput, request: Request):
        try:
            compile(value.code, "strategy.py", "exec")
        except SyntaxError as exc:
            raise HTTPException(422, f"策略第 {exc.lineno} 行：{exc.msg}") from exc
        return request.app.state.strategies.create(value)

    @app.get("/api/strategies/{identifier}")
    def get_strategy(identifier: str, request: Request):
        try:
            return request.app.state.strategies.get(identifier)
        except KeyError as exc:
            raise HTTPException(404, "策略不存在") from exc

    @app.put("/api/strategies/{identifier}")
    def update_strategy(identifier: str, value: StrategyUpdate, request: Request):
        try:
            compile(value.code, "strategy.py", "exec")
            return request.app.state.strategies.update(identifier, value)
        except SyntaxError as exc:
            raise HTTPException(422, f"策略第 {exc.lineno} 行：{exc.msg}") from exc
        except KeyError as exc:
            raise HTTPException(404, "策略不存在") from exc

    @app.delete("/api/strategies/{identifier}")
    def delete_strategy(identifier: str, request: Request):
        try:
            request.app.state.strategies.get(identifier)
            related = [run for run in request.app.state.jobs.list() if run.get("strategy_id") == identifier]
            if any(run["status"] == "running" for run in related):
                raise RuntimeError("策略存在运行中的回测，请先取消后再删除")
            for run in related:
                request.app.state.jobs.delete(run["id"])
            result = request.app.state.strategies.delete(identifier)
            return {**result, "deleted_runs": len(related)}
        except KeyError as exc:
            raise HTTPException(404, "策略不存在") from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get('/api/strategy-folders')
    def strategy_folders(request: Request):
        return request.app.state.strategies.folders()

    @app.post('/api/strategy-folders', status_code=201)
    def create_strategy_folder(value: FolderCreate, request: Request):
        try:
            return request.app.state.strategies.create_folder(value.name)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/strategy-folders/rename")
    def rename_strategy_folder(value: FolderRename, request: Request):
        try:
            return request.app.state.strategies.rename_folder(value.current, value.replacement)
        except KeyError as exc:
            raise HTTPException(404, "策略目录不存在") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/strategies/compile")
    def compile_strategy(value: StrategyCompileRequest):
        try:
            tree = ast.parse(value.strategy, filename="strategy.py", mode="exec")
            compile(tree, "strategy.py", "exec")
        except SyntaxError as exc:
            raise HTTPException(422, f"策略第 {exc.lineno} 行：{exc.msg}") from exc
        callbacks = [
            node.name for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in {"init", "before_trading", "before_open", "handle_bar", "after_trading", "on_order", "on_trade", "on_finish"}
        ]
        if not any(name in callbacks for name in ("before_trading", "before_open", "handle_bar", "after_trading")):
            raise HTTPException(422, "策略至少需要定义一个盘前、行情或盘后回调")
        return {"status": "ok", "message": "编译通过", "callbacks": callbacks}

    @app.get("/api/runs")
    def list_runs(request: Request):
        return request.app.state.jobs.list()

    @app.post("/api/runs", status_code=201)
    def create_run(config: RunConfig, request: Request):
        if data_source == "demo" and (config.end - config.start).days > 90:
            raise HTTPException(
                422,
                "合成测试行情仅用于验证流程，回测区间最多 90 天；长期策略研究请使用真实行情数据源。",
            )
        if config.strategy_id:
            try:
                strategy = request.app.state.strategies.get(config.strategy_id)
                if (config.instrument_type, config.market) != (strategy["instrument_type"], strategy["market"]):
                    raise HTTPException(422, "回测品种与策略不一致")
            except KeyError as exc:
                raise HTTPException(422, "关联的策略不存在") from exc
        # Compile only; execution happens exclusively in the child process.
        try:
            compile(config.strategy, "strategy.py", "exec")
        except SyntaxError as exc:
            raise HTTPException(422, f"策略第 {exc.lineno} 行：{exc.msg}") from exc
        try:
            # Data routing is deployment policy, never a client-selected parameter.
            return request.app.state.jobs.submit(config.model_copy(update={"source": data_source}))
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/previews", status_code=202)
    def create_preview(config: RunConfig, request: Request):
        if data_source == "demo" and (config.end - config.start).days > 90:
            raise HTTPException(422, "合成测试行情的编译预览区间最多 90 天。")
        try:
            compile(config.strategy, "strategy.py", "exec")
            return request.app.state.jobs.submit(
                config.model_copy(update={"source": data_source, "name": "编译预览"}),
                kind="preview",
            )
        except SyntaxError as exc:
            raise HTTPException(422, f"策略第 {exc.lineno} 行：{exc.msg}") from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/previews/{identifier}")
    def get_preview(identifier: str, request: Request):
        try:
            manager = request.app.state.jobs
            preview = manager.get(identifier, detail=False)
            if preview.get("kind") != "preview":
                raise KeyError(identifier)
            return conditional_detail(request, manager, identifier)
        except KeyError as exc:
            raise HTTPException(404, "编译预览不存在") from exc

    @app.get("/api/runs/{identifier}")
    def get_run(identifier: str, request: Request):
        try:
            run = request.app.state.jobs.get(identifier, detail=False)
            if run.get("kind", "run") != "run":
                raise KeyError(identifier)
            return conditional_detail(request, request.app.state.jobs, identifier)
        except KeyError as exc:
            raise HTTPException(404, "回测不存在") from exc

    @app.get("/api/runs/{identifier}/export.xlsx")
    def export_run(identifier: str, request: Request):
        try:
            run = request.app.state.jobs.get(identifier)
            if run.get("kind", "run") != "run":
                raise KeyError(identifier)
            content = export_workbook(run)
        except KeyError as exc:
            raise HTTPException(404, "回测不存在") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(
            content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="quantstone-{identifier}.xlsx"'},
        )

    @app.post("/api/runs/{identifier}/cancel")
    def cancel_run(identifier: str, request: Request):
        try:
            if request.app.state.jobs.get(identifier, detail=False).get("kind", "run") != "run":
                raise KeyError(identifier)
            return request.app.state.jobs.cancel(identifier)
        except KeyError as exc:
            raise HTTPException(404, "回测不存在") from exc

    @app.get("/api/simulations")
    def list_simulations(request: Request):
        return request.app.state.simulations.list()

    @app.post("/api/simulations", status_code=201)
    def create_simulation(value: SimulationCreate, request: Request):
        try:
            source = request.app.state.jobs.get(value.source_run_id)
            if source.get("kind", "run") != "run":
                raise KeyError(value.source_run_id)
            return request.app.state.simulations.create(source, value)
        except KeyError as exc:
            raise HTTPException(404, "来源回测不存在") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/simulations/{identifier}")
    def get_simulation(identifier: str, request: Request):
        try:
            return conditional_detail(request, request.app.state.simulations, identifier)
        except KeyError as exc:
            raise HTTPException(404, "模拟盘不存在") from exc

    @app.get("/api/simulations/{identifier}/export.xlsx")
    def export_simulation(identifier: str, request: Request):
        try:
            value = request.app.state.simulations.get(identifier)
            config = value["config"]
            content = export_workbook({
                **value, "config": config, "start": value["start_date"],
                "end": value["last_completed_date"] or value["start_date"],
                "frequency": config["frequency"], "source": config["source"],
            })
        except KeyError as exc:
            raise HTTPException(404, "模拟盘不存在") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="simulation-{identifier}.xlsx"'})

    @app.put("/api/simulations/{identifier}")
    def update_simulation(identifier: str, value: SimulationUpdate, request: Request):
        try:
            return request.app.state.simulations.update(identifier, value)
        except KeyError as exc:
            raise HTTPException(404, "模拟盘不存在") from exc

    @app.delete("/api/simulations/{identifier}")
    def delete_simulation(identifier: str, request: Request):
        try:
            return request.app.state.simulations.delete(identifier)
        except KeyError as exc:
            raise HTTPException(404, "模拟盘不存在") from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/simulations/{identifier}/advance", status_code=202)
    def advance_simulation(identifier: str, request: Request):
        try:
            return request.app.state.simulations.catch_up(identifier)
        except KeyError as exc:
            raise HTTPException(404, "模拟盘不存在") from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/simulations/{identifier}/catch-up", status_code=202)
    def catch_up_simulation(identifier: str, request: Request):
        try:
            return request.app.state.simulations.catch_up(identifier)
        except KeyError as exc:
            raise HTTPException(404, "模拟盘不存在") from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/simulations/{identifier}/cancel")
    def cancel_simulation(identifier: str, request: Request):
        try:
            return request.app.state.simulations.cancel(identifier)
        except KeyError as exc:
            raise HTTPException(404, "模拟盘不存在") from exc

    @app.get("/api/runs/{identifier}/details/{section}")
    @app.get("/api/simulations/{identifier}/details/{section}")
    def report_details(identifier: str, section: str, request: Request,
                       start: str = "", end: str = "", page: int = Query(1, ge=1),
                       page_size: int = Query(30, ge=1, le=200)):
        from .report_store import details
        manager = request.app.state.simulations if "/simulations/" in request.url.path else request.app.state.jobs
        try:
            directory = manager.path(identifier)
            return details(directory, section, start, end, page, page_size)
        except KeyError as exc:
            raise HTTPException(404, "报告不存在") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="web")
    return app
