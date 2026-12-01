"""Isolated browser smoke test for the current strategy workbench.

The script starts a temporary demo server and never reads or writes var/.
Playwright and its Chromium browser are optional development dependencies.
"""
from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_until_ready(base_url: str, process: subprocess.Popen, timeout: float = 15) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"临时服务提前退出，状态码 {process.returncode}")
        try:
            with urlopen(f"{base_url}/api/environment", timeout=0.5) as response:
                if response.status == 200:
                    return
        except (URLError, TimeoutError):
            time.sleep(0.1)
    raise TimeoutError("临时服务启动超时")


def run_browser(base_url: str) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        failures: list[str] = []
        page.on("pageerror", lambda error: failures.append(str(error)))

        page.goto(base_url, wait_until="networkidle")
        expect(page).to_have_url(base_url.rstrip("/") + "/strategies")
        expect(page.get_by_role("heading", name="策略研究", exact=True)).to_be_visible()
        page.get_by_role("button", name="新建策略").click()
        page.locator("#new-name").fill("浏览器隔离验证")
        page.locator("#new-description").fill("由冒烟测试创建，退出后随临时目录删除")
        page.get_by_role("button", name="创建并进入").click()
        expect(page.locator("#strategy-title")).to_have_text("浏览器隔离验证")

        page.locator("#compile-button").click()
        expect(page.locator("#workspace-run-status")).to_have_text("预览完成", timeout=20_000)
        expect(page.locator('#workspace-chart line[data-chart-grid="vertical"]')).to_have_count(5)
        expect(page.locator('#workspace-chart line[data-chart-grid="horizontal"]')).to_have_count(4)

        page.evaluate(r"""() => window.quantstoneEditor.setValue(
            window.quantstoneEditor.getValue() + '\nimport time\ndef on_finish(c):\n    c.log("实时输出验证")\n    time.sleep(5)\n')""")
        page.locator("#run-button").click()
        page.locator('[data-result-target="logs"]').click()
        expect(page.locator("#detail-content")).to_contain_text("实时输出验证", timeout=20_000)
        expect(page.locator("#status")).not_to_have_text("已完成")
        expect(page.locator("#result-elapsed")).not_to_have_text("耗时 —")
        elapsed_before = page.locator("#result-elapsed").inner_text()
        expect(page.locator("#result-elapsed")).not_to_have_text(elapsed_before, timeout=3000)
        page.locator('[data-result-target="trades"]').click()
        expect(page.locator("#detail-content")).to_contain_text("买入")
        page.locator('[data-result-target="positions"]').click()
        expect(page.locator("#detail-content")).to_contain_text("000001.SZ")
        page.locator('[data-result-target="overview"]').click()
        expect(page.locator("#status")).to_have_text("已完成", timeout=20_000)
        expect(page.locator('#chart line[data-chart-grid="vertical"]')).to_have_count(5)
        expect(page.locator('#chart line[data-chart-grid="horizontal"]')).to_have_count(5)
        expect(page.locator("#chart svg")).to_be_visible()
        elapsed_finished = page.locator("#result-elapsed").inner_text()
        page.wait_for_timeout(1100)
        expect(page.locator("#result-elapsed")).to_have_text(elapsed_finished)

        page.locator('[data-result-target="trades"]').click()
        expect(page.locator("#result-detail-title")).to_have_text("交易明细")
        expect(page.locator("#detail-content")).not_to_contain_text("加载中")
        page.locator('[data-result-target="positions"]').click()
        expect(page.locator("#result-detail-title")).to_have_text("历史持仓")
        page.locator('[data-result-target="logs"]').click()
        expect(page.get_by_role("button", name="正常日志")).to_be_visible()
        page.get_by_role("button", name="警告日志", exact=True).click()
        expect(page.locator("#detail-content")).to_contain_text("暂无警告日志")
        page.get_by_role("button", name="错误日志", exact=True).click()
        expect(page.locator("#detail-content")).to_contain_text("暂无错误日志")

        page.locator('[data-result-target="overview"]').click()
        with page.expect_download() as download:
            page.locator("#export-button").click()
        assert download.value.suggested_filename.endswith(".xlsx")

        page.set_viewport_size({"width": 390, "height": 844})
        page.locator('[data-worktab="code"]').click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not failures, failures
        browser.close()


def main() -> None:
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="quantstone-browser-smoke-") as temporary:
        runs = Path(temporary) / "runs"
        environment = os.environ.copy()
        environment["QUANTSTONE_DATA_SOURCE"] = "demo"
        process = subprocess.Popen(
            [sys.executable, "-m", "quantstone_backtest.cli", "--host", "127.0.0.1",
             "--port", str(port), "--runs-dir", str(runs)],
            cwd=ROOT,
            env=environment,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            wait_until_ready(base_url, process)
            run_browser(base_url)
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    print("Browser smoke passed: isolated strategy, preview, report grids, details, Excel and responsive layout.")


if __name__ == "__main__":
    main()
