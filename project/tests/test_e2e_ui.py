"""Сквозные E2E-тесты пользовательского интерфейса на Playwright (headless Chromium)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PW_DIR = Path("/var/tmp/scratch/critic-pw")
CHROME_BIN = "/home/lich/.cache/ms-playwright/chromium-1194/chrome-linux/chrome"


def _wait_health(port: int, timeout: float = 25.0) -> None:
    deadline = time.time() + timeout
    url = f"http://127.0.0.1:{port}/api/health"
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.4)
    raise RuntimeError(f"Сервер FastAPI не ответил на {url} за {timeout} с")


@pytest.fixture(scope="module")
def live_server_url() -> str:
    port = 8521
    env = os.environ.copy()
    env["PORT"] = str(port)
    env["PYTHONPATH"] = str(ROOT / "project" / "src")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "api.server:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_health(port)
        yield f"http://127.0.0.1:{port}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_e2e_all_four_screens_with_playwright(live_server_url: str) -> None:
    """Проверяет все 4 экрана реальными кликами в headless Chromium."""
    if not Path(CHROME_BIN).exists() or not (PW_DIR / "node_modules" / "playwright-core").exists():
        pytest.skip("Playwright-core или headless Chromium не установлены в окружении")

    script = PW_DIR / "run_e2e_suite.mjs"
    script.write_text(
        f"""
import {{ chromium }} from 'playwright-core';

const URL = '{live_server_url}';
const browser = await chromium.launch({{
  executablePath: '{CHROME_BIN}',
  headless: true,
}});
const page = await browser.newPage({{ viewport: {{ width: 1440, height: 900 }} }});

const pageErrors = [];
const httpErrors = [];
page.on('pageerror', err => pageErrors.push(err.message));
page.on('response', res => {{
  if (res.status() >= 400 && !res.url().includes('favicon')) {{
    httpErrors.push(`${{res.status()}} ${{res.url()}}`);
  }}
}});

function assert(cond, msg) {{
  if (!cond) throw new Error('ASSERTION FAILED: ' + msg);
}}

await page.goto(URL, {{ waitUntil: 'networkidle', timeout: 60000 }});
await page.waitForTimeout(1200);

// === Экран 1: Семантическая сеть ===
// 1.1 Клик по понятию на графе -> проверяем связи > 0
await page.evaluate(() => {{
  const el = document.querySelector('#cy-sn');
  const cy = window.__cySn || (el && el._cyreg && el._cyreg.cy);
  if (cy) {{
    const node = cy.nodes().filter(n => n.id().includes('CchElimTreeRouter')).first();
    if (node.length) node.emit('tap');
  }}
}});
await page.waitForTimeout(900);
const cardText = await page.locator('#sn-tab-card').innerText();
assert(
  cardText.includes('Исходящие связи') || cardText.includes('Входящие связи'),
  'На карточке понятия должны отображаться Исходящие/Входящие связи: ' + cardText.slice(0, 200)
);
assert(!cardText.includes('Собственные связи (0)'), 'Не должно быть "Собственные связи (0)" у CchElimTreeRouter');

// 1.2 Вкладка SPARQL -> дефолтный запрос возвращает > 0 строк
await page.locator('#sn-subtabs button', {{ hasText: 'SPARQL' }}).first().click();
await page.waitForTimeout(400);
await page.locator('#btn-sn-run-sparql').click();
await page.waitForTimeout(1000);
const sparqlRows = await page.locator('#sn-sparql-result tbody tr').count();
assert(sparqlRows > 0, `Дефолтный SPARQL должен возвращать > 0 строк, получено ${{sparqlRows}}`);

// 1.3 Вкладка «Проверка сети» -> кнопка есть и работает
await page.locator('#sn-subtabs button', {{ hasText: 'Проверка сети' }}).first().click();
await page.waitForTimeout(800);
const validateBtnVisible = await page.locator('#btn-sn-validate-tab').isVisible();
assert(validateBtnVisible, 'Во вкладке Проверка сети должна быть видимая кнопка #btn-sn-validate-tab');
const validateText = await page.locator('#sn-val-result').innerText();
assert(validateText.trim().length > 10, 'Результат проверки сети не должен быть пустым');

// === Экран 2: Фреймы ===
await page.locator('#main-tabs button', {{ hasText: 'Фреймы' }}).first().click();
await page.waitForTimeout(1000);
await page.locator('#frames-instances-list .instance-card, #frames-instances-list > div').first().click();
await page.waitForTimeout(900);
const frameCardText = await page.locator('#frame-tab-card').innerText();
assert(
  frameCardText.includes('Override') || frameCardText.includes('Same') || frameCardText.includes('Unique') || frameCardText.includes('Range'),
  'В таблице слотов фрейма должны быть читаемые метки наследования (Override/Same/Unique/Range): ' + frameCardText.slice(0, 200)
);

// === Экран 3: Сценарии ===
await page.locator('#main-tabs button', {{ hasText: 'Сценарии' }}).first().click();
await page.waitForTimeout(1000);
await page.locator('#btn-sc-start').click();
await page.waitForTimeout(1000);
await page.locator('#btn-sc-step').click();
await page.waitForTimeout(1000);
const scenText = await page.locator('#screen-scenarios').innerText();
assert(!scenText.includes('1. 1.'), 'В сценариях не должно быть дубля нумерации "1. 1."');
assert(!scenText.includes('StepStrictPriorityRoundV2'), 'В сценариях не должно быть старых жаргонных кодов StepStrictPriorityRoundV2');
assert(!scenText.includes('R-D-3'), 'В сценариях не должно быть старых жаргонных кодов R-D-3');

// === Экран 4: Правила и вывод ===
await page.locator('#main-tabs button', {{ hasText: 'Правила и вывод' }}).first().click();
await page.waitForTimeout(1000);
await page.locator('#rules-list .rule-card, #rules-list > div').first().click();
await page.waitForTimeout(700);
const ruleCardText = await page.locator('#rules-card-box').innerText();
assert(
  ruleCardText.includes('PREFIX') || ruleCardText.includes('INSERT') || ruleCardText.includes('WHERE'),
  'Клик по правилу слева должен открывать карточку правила справа с SPARQL Update: ' + ruleCardText.slice(0, 200)
);
await page.locator('#btn-rules-forward').click();
await page.waitForTimeout(1500);
const traceRows = await page.locator('#rules-trace-box tbody tr').count();
assert(traceRows > 0, `После нажатия «Запустить прямой вывод» трасса должна содержать > 0 строк, получено ${{traceRows}}`);

assert(pageErrors.length === 0, 'JS pageErrors: ' + JSON.stringify(pageErrors));
assert(httpErrors.length === 0, 'HTTP errors: ' + JSON.stringify(httpErrors));

await browser.close();
console.log('E2E_ALL_PASSED');
""",
        encoding="utf-8",
    )

    res = subprocess.run(
        ["node", str(script)],
        cwd=str(PW_DIR),
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert res.returncode == 0, f"Playwright E2E failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "E2E_ALL_PASSED" in res.stdout
