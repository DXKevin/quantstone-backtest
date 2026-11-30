from decimal import Decimal

from quantstone_backtest.report_store import summary, details
from quantstone_backtest.storage import write_json
from quantstone_backtest.performance import performance_metrics


def test_summary_preserves_full_metrics_and_daily_amounts(tmp_path):
    trades = [{"timestamp": f"2026-11-{2+i//3:02}T09:30:00", "side":"sell" if i%2 else "buy",
               "price": "10.05", "quantity": 100, "realized_pnl": "2" if i%3 else "-1"} for i in range(65)]
    rows = [{"date":"2026-11-02","net_value":"1.1","benchmark_net_value":"1.02"}]
    result = {"trades":trades,"equity_curve":rows,"position_history":[{"date":"2026-11-02","positions":[{"symbol":"000001.SZ"}]}],"logs":[{"time":"2026-11-02T15:01:00","message":"test"}]}
    write_json(tmp_path / "result.json", result)
    value = summary(tmp_path)
    assert value["lazy_details"]
    assert value["position_history"] == []
    assert value["performance"] == performance_metrics(rows,trades)
    assert sum(Decimal(t["price"])*Decimal(str(t["quantity"])) for t in value["trades"]) == Decimal("1005")*65
    pages = [details(tmp_path,"trades",page=page) for page in (1,2,3)]
    assert [len(page["items"]) for page in pages] == [30,30,5]
    assert sum(len(page["items"]) for page in pages) == 65
    filtered = details(tmp_path,"trades",start="2026-11-02",end="2026-11-02")
    assert filtered["total"] == 3
    assert details(tmp_path,"positions")["items"][0]["positions"][0]["symbol"] == "000001.SZ"
    result["logs"].append({"time":"2026-11-03T15:01:00","message":"new"})
    write_json(tmp_path / "result.json", result)
    assert details(tmp_path,"logs")["total"] == 2


def test_corrupt_derived_index_rebuilds(tmp_path):
    write_json(tmp_path / "result.json", {"logs": [{"time": "2026-11-02", "message": "kept"}]})
    (tmp_path / "report.sqlite").write_bytes(b"broken")
    assert details(tmp_path, "logs")["items"][0]["message"] == "kept"
