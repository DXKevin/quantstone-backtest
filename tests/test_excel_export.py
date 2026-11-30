from io import BytesIO
import json
from zipfile import ZipFile
from xml.etree import ElementTree

from fastapi.testclient import TestClient

from quantstone_backtest.api import create_app
from quantstone_backtest.excel_export import export_workbook


def test_export_workbook_has_separate_result_sheets():
    run = {
        "id": "a" * 32, "name": "均线策略", "start": "2026-01-01", "end": "2026-01-31",
        "frequency": "1d", "instrument_type": "stock", "market": "A股",
        "created_at": "2026-01-01T01:00:00+00:00", "finished_at": "2026-01-01T01:01:00+00:00",
        "result": {
            "benchmark": {"symbol": "000300.SH"},
            "metrics": {"total_return": "0.12", "trade_count": 1},
            "account": {"initial_cash": "1000000", "available_cash": "800000", "market_value": "220000", "equity": "1020000", "realized_pnl": "0", "unrealized_pnl": "20000", "total_pnl": "20000", "total_fees": "5", "net_value": "1.02"},
            "equity_curve": [
                {"date": "2026-01-02", "equity": "1020000", "net_value": "1.02", "benchmark_net_value": "1.01", "excess_net_value": "1.0099"},
                {"date": "2026-01-05", "equity": "1040000", "net_value": "1.04", "benchmark_net_value": "1.015", "excess_net_value": "1.0246"},
            ],
            "trades": [
                {"timestamp": "2026-01-02T09:30:00+08:00", "symbol": "000001.SZ", "name": "平安银行", "side": "buy", "price": "10", "quantity": "100", "fees": {"commission": "5"}},
                {"timestamp": "2026-01-05T09:30:00+08:00", "symbol": "000001.SZ", "name": "平安银行", "side": "sell", "price": "10.4", "quantity": "100", "fees": {"commission": "5"}, "realized_pnl": "30"},
            ],
            "position_history": [{"date": "2026-01-02", "equity": "1020000", "cash": "800000", "market_value": "220000", "total_pnl": "20000", "positions": [{"symbol": "000001.SZ", "name": "平安银行", "quantity": "100", "sellable": "0", "average_cost": "10", "price": "10.2", "market_value": "1020", "unrealized_pnl": "20"}]}],
            "logs": [{"time": "2026-01-02T15:00:00+08:00", "message": "成交"}],
        },
        "console": "策略输出", "error_console": "",
    }
    content = export_workbook(run)
    assert content.startswith(b"PK")
    with ZipFile(BytesIO(content)) as archive:
        workbook = archive.read("xl/workbook.xml").decode()
        strings = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
        values = ["".join(node.itertext()) for node in strings]
        performance = ElementTree.fromstring(archive.read("xl/worksheets/sheet2.xml"))
    for name in ("回测信息", "绩效指标", "账户摘要", "净值曲线", "成交明细", "历史持仓", "运行日志"):
        assert f'name="{name}"' in workbook
    namespace = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    text = "\n".join(
        values[int(cell.find("x:v", namespace).text)]
        for cell in performance.findall(".//x:c[@t='s']", namespace)
    )
    for label in (
        "策略收益", "基准收益", "策略年化收益率", "基准年化收益", "Alpha", "Beta", "Sharpe",
        "Sortino", "Information Ratio", "Volatility", "最大回撤", "Tracking Error",
        "Downside Risk", "胜率", "次胜率",
    ):
        assert label in text
    assert "账户总资产" not in text
    assert "成交笔数" not in text


def test_completed_run_can_be_downloaded_as_xlsx(tmp_path):
    identifier = "b" * 32
    directory = tmp_path / "runs" / identifier
    directory.mkdir(parents=True)
    job = {
        "id": identifier, "name": "测试策略", "status": "completed", "kind": "run",
        "created_at": "2026-01-01T01:00:00+00:00", "finished_at": "2026-01-01T01:01:00+00:00",
        "source": "demo", "frequency": "1d", "start": "2026-01-01", "end": "2026-01-31",
    }
    (directory / "job.json").write_text(json.dumps(job), encoding="utf-8")
    (directory / "config.json").write_text("{}", encoding="utf-8")
    (directory / "result.json").write_text(json.dumps({"metrics": {}}), encoding="utf-8")
    with TestClient(create_app(tmp_path / "runs", data_source="demo")) as client:
        response = client.get(f"/api/runs/{identifier}/export.xlsx")
    assert response.status_code == 200
    assert response.content.startswith(b"PK")
    assert response.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument")
    assert response.headers["content-disposition"].endswith(f'quantstone-{identifier}.xlsx"')
