"""Browser check for factor research; all inputs and outputs are temporary."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from playwright.sync_api import sync_playwright, expect
from browser_smoke import ROOT, free_port, wait_until_ready


def main():
    with tempfile.TemporaryDirectory(prefix='quantstone-factor-smoke-') as temporary:
        root = Path(temporary)
        source = root / 'input.csv'
        source.write_text('symbol,as_of,available_at,value\n000001.SZ,2026-01-05T09:24:59+08:00,2026-01-05T09:25:00+08:00,1.2\n000002.SZ,2026-01-05T09:24:59+08:00,2026-01-05T09:25:00+08:00,2.4\n')
        port = free_port()
        base = f'http://127.0.0.1:{port}'
        env = dict(os.environ, QUANTSTONE_DATA_SOURCE='demo')
        with (root/'server.log').open('w') as log:
            process = subprocess.Popen([sys.executable, '-m', 'quantstone_backtest.cli', '--host','127.0.0.1','--port',str(port),'--runs-dir',str(root/'runs')], cwd=ROOT, env=env, stdout=log, stderr=log)
            try:
                wait_until_ready(base, process)
                with sync_playwright() as p:
                    browser=p.chromium.launch(headless=True)
                    page=browser.new_page(viewport={'width':1440,'height':1000})
                    errors=[]
                    page.on('pageerror', lambda e: errors.append(str(e)))
                    page.goto(base+'/factors')
                    expect(page.locator('#factor-list-view .page-heading')).to_contain_text('因子开发')
                    expect(page.locator('.factor-domain-nav')).to_contain_text('因子开发')
                    expect(page.locator('#factor-status-filter')).to_be_visible()
                    expect(page.locator('#factor-empty')).to_be_visible()
                    page.locator('#factor-new').click()
                    expect(page.locator('#factor-create-dialog')).to_be_visible()
                    page.locator('#factor-create-cancel').click()
                    expect(page.locator('#factor-create-dialog')).not_to_be_visible()
                    page.locator('#factor-new').click()
                    page.locator('#factor-create-name').fill('测试因子')
                    page.locator('#factor-create-folder').fill('价量因子/动量')
                    page.locator('#factor-create-tags').fill('动量、日频')
                    page.locator('#factor-create-submit').click()
                    expect(page.locator('#factor-workspace')).to_be_visible()
                    expect(page.locator('.cm-editor')).to_be_visible()
                    import json
                    page.screenshot(path='/tmp/quantstone-factor-workspace.png',full_page=True)
                    page.locator('#factor-params').fill(json.dumps({'input_path':str(source)}))
                    page.locator('#factor-start').fill('2026-01-05')
                    page.locator('#factor-end').fill('2026-01-05')
                    page.locator('#factor-run').click()
                    expect(page.locator('#factor-progress')).to_contain_text('已完成',timeout=20000)
                    page.locator('[data-factor-tab="result"]').click()
                    expect(page.locator('#factor-section')).to_be_visible()
                    expect(page.locator('#section-values tr')).to_have_count(2)
                    expect(page.locator('#section-values tr').first).to_contain_text('000002.SZ')
                    page.locator('#section-search').fill('000001.SZ')
                    page.locator('#section-query').click()
                    expect(page.locator('#section-values tr')).to_have_count(1)
                    expect(page.locator('#section-values tr td').first).to_have_text('2')
                    page.locator('#factor-quality-tab').click()
                    expect(page.locator('#factor-metrics')).to_contain_text('1.8')
                    expect(page.locator('#factor-values tr')).to_have_count(2)
                    page.locator('#factor-detection-tab').click()
                    expect(page.locator('.detection-history')).to_be_visible()
                    expect(page.locator('#detection-history-empty')).to_be_visible()
                    page.locator('#factor-quality-tab').click()
                    page.locator('#factor-value-symbol').fill('000001.SZ')
                    page.locator('#factor-value-search').click()
                    expect(page.locator('#factor-values tr')).to_have_count(1)
                    with page.expect_download() as download:
                        page.locator('#factor-download').click()
                    assert download.value.suggested_filename.endswith('.parquet')
                    page.locator('[data-factor-tab="history"]').click()
                    expect(page.locator('#factor-runs tr')).to_have_count(1)
                    page.locator('#factor-runs tr').click()
                    expect(page.locator('#factor-result-content')).to_be_visible()
                    page.screenshot(path='/tmp/quantstone-factor-result.png',full_page=True)
                    page.goto(base+'/factors')
                    expect(page.locator('#factor-list .folder-row')).to_have_count(1)
                    expect(page.locator('#factor-list .folder-name')).to_have_text('价量因子/动量')
                    expect(page.locator('#factor-list .factor-list-row')).to_have_count(1)
                    expect(page.locator('#factor-list .factor-list-row')).to_contain_text('已完成')
                    expect(page.locator('#factor-list .factor-tags')).to_contain_text('动量')
                    expect(page.locator('#factor-list .factor-list-row td').nth(3)).to_have_text('1')
                    page.locator('#factor-list .folder-rename').click()
                    page.locator('#factor-list .folder-rename-input').fill('价量因子/趋势')
                    page.locator('#factor-list .folder-rename-save').click()
                    expect(page.locator('#factor-list .folder-name')).to_have_text('价量因子/趋势')
                    page.screenshot(path='/tmp/quantstone-factor-list.png',full_page=True)
                    page.goto(base+'/factors/library')
                    expect(page.locator('#factor-library-view')).to_be_visible()
                    page.goto(base+'/factors/reviews')
                    expect(page.locator('#factor-reviews-view')).to_be_visible()
                    page.set_viewport_size({'width':390,'height':844})
                    expect(page.locator('#factor-reviews-view .page-heading')).to_be_visible()
                    assert not errors, errors
                    browser.close()
            finally:
                process.terminate()
                process.wait(timeout=15)
    print('Factor browser smoke passed: create, edit, run, statistics, filters, history, download.')


if __name__=='__main__':
    main()
