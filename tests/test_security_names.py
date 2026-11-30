from quantstone_backtest.security_names import SecurityNameResolver


def test_resolves_historical_name_and_enriches_result_records():
    resolver = SecurityNameResolver([
        {"ts_code": "000001.SZ", "name": "深发展A", "start_date": "2007-06-20", "end_date": "2012-08-01"},
        {"ts_code": "000001.SZ", "name": "平安银行", "start_date": "2012-08-02", "end_date": None},
    ])
    result = {
        "trades": [{"symbol": "000001.SZ", "timestamp": "2010-01-04T09:30:00+08:00"}],
        "orders": [{"symbol": "000001.SZ", "created_at": "2020-01-02T15:00:00+08:00"}],
        "position_history": [{"date": "2020-01-02", "positions": [{"symbol": "000001.SZ"}]}],
        "account": {"positions": [{"symbol": "000001.SZ"}]},
        "logs": [{"time": "2020-01-02T15:00:00+08:00", "message": "交易 000001.SZ"}],
    }

    resolver.enrich(result, "2020-01-02")

    assert result["trades"][0]["name"] == "深发展A"
    assert result["orders"][0]["name"] == "平安银行"
    assert result["position_history"][0]["positions"][0]["name"] == "平安银行"
    assert result["account"]["positions"][0]["name"] == "平安银行"
    assert result["logs"][0]["message"] == "交易 000001.SZ 平安银行"
    resolver.enrich(result, "2020-01-02")
    assert result["logs"][0]["message"] == "交易 000001.SZ 平安银行"


def test_returns_none_outside_name_interval():
    resolver = SecurityNameResolver([
        {"ts_code": "000001.SZ", "name": "平安银行", "start_date": "2012-08-02", "end_date": None},
    ])
    assert resolver.name("000001.SZ", "2012-08-01") is None
    assert resolver.name("000001.SZ", "2012-08-02") == "平安银行"
