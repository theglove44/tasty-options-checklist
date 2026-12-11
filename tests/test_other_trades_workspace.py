from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import threading
import urllib.error
import urllib.request

import pytest

from tasty.dashboard_server import (
    DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER,
    create_dashboard_server,
)
from tasty_checklist import render_other_trades_dashboard_html
from datetime import date


WORKSPACE_DIR = Path(__file__).resolve().parent.parent / "tasty" / "other_trades" / "static"


def _start_server(tmp_path: Path, *, with_workspace: bool = True):
    dashboard = tmp_path / "other_dashboard.html"
    dashboard.write_text(
        f'<html data-upload-token="{DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER}"><body>Legacy</body></html>',
        encoding="utf-8",
    )
    server = create_dashboard_server(
        dashboard,
        tmp_path / "screenshots",
        0,
        workspace_dir=WORKSPACE_DIR if with_workspace else None,
        other_trades_data=(lambda resource, trade_id: {"trades": []} if resource == "facts" else {"snapshots": [], "coverage": {}}),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_port}"


def _stop_server(server, thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_workspace_index_and_legacy_route_inject_token(tmp_path: Path):
    server, thread, base_url = _start_server(tmp_path, with_workspace=True)
    try:
        for path in ("/workspace", "/workspace/"):
            with urllib.request.urlopen(f"{base_url}{path}") as resp:
                assert resp.status == 200
                assert resp.headers["Content-Type"] == "text/html; charset=utf-8"
                assert resp.headers["Cache-Control"] == "no-store"
                assert resp.headers["X-Content-Type-Options"] == "nosniff"
                body = resp.read().decode("utf-8")
            assert server.upload_token in body
            assert DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER not in body
            assert '/workspace/assets/js/app.js' in body

        with urllib.request.urlopen(f"{base_url}/legacy") as resp:
            assert resp.status == 200
            legacy_body = resp.read().decode("utf-8")
        assert server.upload_token in legacy_body
        assert "Legacy" in legacy_body
    finally:
        _stop_server(server, thread)


def test_workspace_returns_404_when_not_configured(tmp_path: Path):
    server, thread, base_url = _start_server(tmp_path, with_workspace=False)
    try:
        for path in ("/workspace", "/workspace/assets/styles.css"):
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(f"{base_url}{path}")
            assert exc.value.code == 404
    finally:
        _stop_server(server, thread)


def test_workspace_serves_static_es_modules_and_blocks_traversal(tmp_path: Path):
    server, thread, base_url = _start_server(tmp_path, with_workspace=True)
    try:
        expected_assets = {
            "/workspace/assets/styles.css": "text/css; charset=utf-8",
            "/workspace/assets/js/app.js": "application/javascript; charset=utf-8",
            "/workspace/assets/js/state.js": "application/javascript; charset=utf-8",
            "/workspace/assets/js/format.js": "application/javascript; charset=utf-8",
            "/workspace/assets/js/charts.js": "application/javascript; charset=utf-8",
            "/workspace/assets/js/drawer.js": "application/javascript; charset=utf-8",
        }
        for path, expected_ct in expected_assets.items():
            with urllib.request.urlopen(f"{base_url}{path}") as resp:
                assert resp.status == 200
                assert resp.headers["Content-Type"] == expected_ct
                assert len(resp.read()) > 50

        blocked_paths = [
            "/workspace/assets/../api.py",
            "/workspace/assets/%2e%2e/api.py",
            "/workspace/assets/.env",
            "/workspace/assets/nonexistent.js",
        ]
        for bad_path in blocked_paths:
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(f"{base_url}{bad_path}")
            assert exc.value.code == 404
    finally:
        _stop_server(server, thread)


def test_legacy_other_dashboard_links_to_workspace():
    html_text = render_other_trades_dashboard_html([], date(2026, 6, 1))
    assert 'href="/workspace"' in html_text


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_workspace_es_modules_state_and_format_logic():
    state_url = (WORKSPACE_DIR / "js" / "state.js").as_uri()
    format_url = (WORKSPACE_DIR / "js" / "format.js").as_uri()
    script = f"""
import assert from "node:assert/strict";
import {{ applyFilters, computeSummary, computeEquitySeries, groupByStrategy, buildCalendarWeeks }} from {json.dumps(state_url)};
import {{ formatMoney, dteBucket }} from {json.dumps(format_url)};

const trades = [
  {{
    trade_id: "t1", symbol: "AAPL", strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-05-01T14:00:00Z", closed_at: "2026-05-12T15:00:00Z",
    dte_at_entry: 35, hold_days: 11, gross_pnl: 150, fees: {{ total: 2.5 }},
    fee_match_status: "verified", after_cost_pnl: 147.5, max_risk: 350,
    r_multiple: 150 / 350, entry_vix_regime: "Normal (15-20)", tags: ["setup-a"],
    coverage: {{ known_pnl: true, fees_matched: true, max_risk: true, entry_vix: true }}
  }},
  {{
    trade_id: "t2", symbol: "MSFT", strategy_type: "iron-condor", status: "CLOSED",
    opened_at: "2026-05-05T14:00:00Z", closed_at: "2026-05-18T15:00:00Z",
    dte_at_entry: 18, hold_days: 13, gross_pnl: -100, fees: null,
    fee_match_status: "unmatched", after_cost_pnl: null, max_risk: 400,
    r_multiple: -0.25, entry_vix_regime: "Elevated (20-30)", tags: ["earnings"],
    coverage: {{ known_pnl: true, fees_matched: false, max_risk: true, entry_vix: true }}
  }},
  {{
    trade_id: "t3", symbol: "AAPL", strategy_type: "put-credit-spread", status: "OPEN",
    opened_at: "2026-05-20T14:00:00Z", closed_at: null,
    dte_at_entry: 42, hold_days: null, gross_pnl: null, fees: null,
    fee_match_status: "unmatched", after_cost_pnl: null, max_risk: 500,
    r_multiple: null, entry_vix_regime: "Normal (15-20)", tags: [],
    coverage: {{ known_pnl: false, fees_matched: false, max_risk: true, entry_vix: true }}
  }},
];

assert.equal(formatMoney(150), "+$150");
assert.equal(formatMoney(-12.5), "-$12.50");
assert.equal(dteBucket(5), "0-7");
assert.equal(dteBucket(18), "8-21");
assert.equal(dteBucket(35), "22-45");
assert.equal(dteBucket(60), "46+");

const summary = computeSummary(trades);
assert.equal(summary.grossNet, 50);
assert.equal(summary.verifiedFeeCount, 1);
assert.equal(summary.afterCostNet, 147.5);
assert.equal(summary.openCount, 1);
assert.equal(summary.openKnownRisk, 500);
assert.equal(summary.maxDd, -100);

const filtered = applyFilters(trades, {{ period: "all", strategy: "put-credit-spread", symbol: "", dte: "", vix: "", status: "", q: "" }});
assert.equal(filtered.length, 2);

const series = computeEquitySeries(trades);
assert.equal(series.length, 2);
assert.equal(series[0].cum, 150);
assert.equal(series[1].cum, 50);
assert.equal(series[1].dd, -100);

const groups = groupByStrategy(trades);
assert.equal(groups[0].key, "put-credit-spread");
assert.equal(groups[1].key, "iron-condor");

const weeks = buildCalendarWeeks(trades, 2026, 5);
const totalTrades = weeks.reduce((acc, w) => acc + w.weekTrades, 0);
assert.equal(totalTrades, 2);
console.log("OK");
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "OK"
