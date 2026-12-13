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
import tasty_checklist as checklist_module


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


def test_workspace_cutover_serves_root_and_workspace_and_retires_legacy(tmp_path: Path):
    server, thread, base_url = _start_server(tmp_path, with_workspace=True)
    try:
        for path in ("/", "/workspace", "/workspace/"):
            with urllib.request.urlopen(f"{base_url}{path}") as resp:
                assert resp.status == 200
                assert resp.headers["Content-Type"] == "text/html; charset=utf-8"
                assert resp.headers["Cache-Control"] == "no-store"
                assert resp.headers["X-Content-Type-Options"] == "nosniff"
                body = resp.read().decode("utf-8")
            assert server.upload_token in body
            assert DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER not in body
            assert '/workspace/assets/js/app.js' in body
            assert '/legacy' not in body
            assert 'Legacy view' not in body
            for tab in ("overview", "exits", "explore", "risk", "simulate", "reports", "journal", "calendar"):
                assert f'data-tab="{tab}"' in body
                assert f'data-panel="{tab}"' in body
            assert 'data-report-modal' in body
            assert 'sandbox="allow-modals allow-same-origin"' in body

        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(f"{base_url}/legacy")
        assert exc.value.code == 404
    finally:
        _stop_server(server, thread)


def test_workspace_returns_404_when_not_configured_and_preserves_0dte_root(tmp_path: Path):
    server, thread, base_url = _start_server(tmp_path, with_workspace=False)
    try:
        with urllib.request.urlopen(f"{base_url}/") as resp:
            assert resp.status == 200
            root_body = resp.read().decode("utf-8")
        assert server.upload_token in root_body
        assert DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER not in root_body
        assert "Legacy" in root_body
        assert "/workspace/assets/js/app.js" not in root_body

        for path in ("/workspace", "/workspace/", "/workspace/assets/styles.css", "/legacy"):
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
            "/workspace/assets/js/pivot.js": "application/javascript; charset=utf-8",
            "/workspace/assets/js/risk.js": "application/javascript; charset=utf-8",
            "/workspace/assets/js/simulator.js": "application/javascript; charset=utf-8",
            "/workspace/assets/js/reports.js": "application/javascript; charset=utf-8",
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


def test_legacy_inline_performance_ui_retired_while_backend_analytics_remain():
    for retired in (
        "OTHER_PERFORMANCE_CSS",
        "OTHER_PERFORMANCE_SCRIPT",
        "render_other_trades_performance_html",
        "render_other_trades_projection_html",
    ):
        assert not hasattr(checklist_module, retired)

    for preserved in (
        "other_trades_rows",
        "other_trades_performance_payload",
        "build_other_trades_performance_report",
        "other_trades_filtered_performance",
        "other_trades_filtered_report",
    ):
        assert callable(getattr(checklist_module, preserved))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_workspace_es_modules_state_and_format_logic():
    state_url = (WORKSPACE_DIR / "js" / "state.js").as_uri()
    format_url = (WORKSPACE_DIR / "js" / "format.js").as_uri()
    script = f"""
import assert from "node:assert/strict";
import {{ applyFilters, computeSummary, computeEquitySeries, groupByStrategy, buildCalendarWeeks }} from {json.dumps(state_url)};
import {{ formatMoney, dteBucket, closeLabel, feeStatusLabel }} from {json.dumps(format_url)};

for (const [source, label] of [
  ["FILL_RECONCILED", "Closed by fill"], ["CSV_RECONCILED", "Closed (CSV)"],
  ["EXPIRED", "Expired"], ["CASH_SETTLED", "Cash settled"], ["UNKNOWN", "Close unconfirmed"],
]) {{
  const row = {{ status: "CLOSED", realised_pnl_source: source, fee_match_status: "unmatched" }};
  assert.equal(closeLabel(row), label);
  assert.equal(feeStatusLabel(row.fee_match_status), "Fees unverified");
}}
assert.equal(closeLabel({{ status: "EXPIRED" }}), "Expired");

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


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_workspace_es_modules_pivot_explorer_and_bootstrap():
    state_url = (WORKSPACE_DIR / "js" / "state.js").as_uri()
    pivot_url = (WORKSPACE_DIR / "js" / "pivot.js").as_uri()
    script = f"""
import assert from "node:assert/strict";
import {{ ALLOWED_TABS, readFiltersFromUrl }} from {json.dumps(state_url)};
import {{
  buildPivotMatrix,
  cellGlobalFilterPatch,
  computeBootstrapCI,
  entryWeekdayBucket,
  formatPivotMetric,
  holdPeriodBucket,
  pivotCellKey,
  thinSampleLevel,
}} from {json.dumps(pivot_url)};

// URL tab state
assert.equal(ALLOWED_TABS.has("explore"), true);
const parsed = readFiltersFromUrl("?tab=explore&vix=15-20&dte=22-45");
assert.equal(parsed.tab, "explore");
assert.equal(parsed.vix, "15-20");
assert.equal(parsed.dte, "22-45");

// Bucketing helpers
assert.equal(entryWeekdayBucket("2026-05-04T14:00:00Z"), "Mon");
assert.equal(entryWeekdayBucket("2026-05-05T14:00:00Z"), "Tue");
assert.equal(entryWeekdayBucket("2026-05-06T14:00:00Z"), "Wed");
assert.equal(entryWeekdayBucket("2026-05-07T14:00:00Z"), "Thu");
assert.equal(entryWeekdayBucket("2026-05-08T14:00:00Z"), "Fri");
assert.equal(entryWeekdayBucket(null), "Unknown");

assert.equal(holdPeriodBucket(0), "0-1d");
assert.equal(holdPeriodBucket(1), "0-1d");
assert.equal(holdPeriodBucket(5), "2-5d");
assert.equal(holdPeriodBucket(14), "6-14d");
assert.equal(holdPeriodBucket(21), "15-30d");
assert.equal(holdPeriodBucket(45), "31+d");
assert.equal(holdPeriodBucket(null), "Unknown");

assert.equal(thinSampleLevel(0), "empty");
assert.equal(thinSampleLevel(4), "critical");
assert.equal(thinSampleLevel(5), "warn");
assert.equal(thinSampleLevel(9), "warn");
assert.equal(thinSampleLevel(10), "ok");

// Build synthetic trades spanning multiple dimensions
const trades = [
  // 6 put-credit-spread trades in 22-45 DTE (5 wins, 1 loss) -> warn sample (n=6)
  ...Array.from({{ length: 5 }}, (_, i) => ({{
    trade_id: `pcs-win-${{i}}`, symbol: i < 3 ? "SPY" : "QQQ",
    strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-05-04T14:00:00Z", closed_at: `2026-05-${{String(10 + i).padStart(2, "0")}}T15:00:00Z`,
    dte_at_entry: 30, hold_days: 6 + i, gross_pnl: 100 + i * 10,
    r_multiple: 0.25 + i * 0.05, entry_vix_regime: "15-20",
    tags: i === 0 ? ["core", "high-iv"] : ["core"],
  }})),
  {{
    trade_id: "pcs-loss-0", symbol: "SPY",
    strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-05-05T14:00:00Z", closed_at: "2026-05-08T15:00:00Z",
    dte_at_entry: 28, hold_days: 3, gross_pnl: -150,
    r_multiple: -0.5, entry_vix_regime: "20-25",
    tags: ["earnings"],
  }},
  // 2 iron-condor trades in 8-21 DTE -> critical thin sample (n=2)
  {{
    trade_id: "ic-1", symbol: "IWM",
    strategy_type: "iron-condor", status: "EXPIRED",
    opened_at: "2026-05-06T14:00:00Z", closed_at: "2026-05-20T20:00:00Z",
    dte_at_entry: 14, hold_days: 14, gross_pnl: 200,
    r_multiple: 0.4, entry_vix_regime: "<15",
    tags: [],
  }},
  {{
    trade_id: "ic-2", symbol: "AAPL",
    strategy_type: "iron-condor", status: "CLOSED",
    opened_at: "2026-05-08T14:00:00Z", closed_at: "2026-05-09T15:00:00Z",
    dte_at_entry: 18, hold_days: 1, gross_pnl: -80,
    r_multiple: -0.2, entry_vix_regime: "25+",
    tags: ["high-iv"],
  }},
  // Open trade should be excluded from realised pivot cells
  {{
    trade_id: "open-1", symbol: "MSFT",
    strategy_type: "iron-condor", status: "OPEN",
    opened_at: "2026-05-21T14:00:00Z", closed_at: null,
    dte_at_entry: 35, hold_days: null, gross_pnl: null,
    r_multiple: null, entry_vix_regime: "15-20",
    tags: ["core"],
  }},
];

// 1. Strategy x DTE matrix
const mExp = buildPivotMatrix(trades, {{ rowDim: "strategy", colDim: "dte", metric: "expectancy" }});
assert.equal(mExp.grandTotal.n, 8);
assert.equal(mExp.grandTotal.grossNet, 570);
assert.deepEqual(mExp.cols.map((c) => c.key), ["8-21", "22-45"]);
assert.deepEqual(mExp.rows.map((r) => r.key), ["put-credit-spread", "iron-condor"]);

const pcsCell = mExp.cells[pivotCellKey("put-credit-spread", "22-45")];
assert.equal(pcsCell.n, 6);
assert.equal(pcsCell.thinLevel, "warn");
assert.equal(pcsCell.grossNet, 450);
assert.equal(pcsCell.expectancy, 75);
assert.equal(pcsCell.profitFactor, 600 / 150);

const icCell = mExp.cells[pivotCellKey("iron-condor", "8-21")];
assert.equal(icCell.n, 2);
assert.equal(icCell.thinLevel, "critical");
assert.equal(icCell.grossNet, 120);
assert.equal(icCell.expectancy, 60);

const emptyCell = mExp.cells[pivotCellKey("put-credit-spread", "8-21")];
assert.equal(emptyCell.n, 0);
assert.equal(emptyCell.thinLevel, "empty");

// 2. Metric switching (win_rate, profit_factor, avg_r, gross_pnl)
const mWr = buildPivotMatrix(trades, {{ rowDim: "strategy", colDim: "dte", metric: "win_rate" }});
assert.equal(mWr.cells[pivotCellKey("put-credit-spread", "22-45")].metricValue, 5 / 6);
assert.equal(formatPivotMetric("win_rate", 0.5), "50%");

const mPf = buildPivotMatrix(trades, {{ rowDim: "strategy", colDim: "dte", metric: "profit_factor" }});
assert.equal(mPf.cells[pivotCellKey("put-credit-spread", "22-45")].metricValue, 4);
assert.equal(formatPivotMetric("profit_factor", Infinity), "∞");

const mR = buildPivotMatrix(trades, {{ rowDim: "strategy", colDim: "dte", metric: "avg_r" }});
assert.ok(Math.abs(mR.cells[pivotCellKey("iron-condor", "8-21")].metricValue - 0.1) < 1e-9);

// 3. Tag multi-valued dimension & deduplicated totals
const mTag = buildPivotMatrix(trades, {{ rowDim: "tag", colDim: "strategy", metric: "gross_pnl" }});
assert.equal(mTag.isMultiValued, true);
assert.equal(mTag.cells[pivotCellKey("core", "put-credit-spread")].n, 5);
assert.equal(mTag.cells[pivotCellKey("high-iv", "put-credit-spread")].n, 1);
assert.equal(mTag.cells[pivotCellKey("__untagged__", "iron-condor")].n, 1);
// Column total for put-credit-spread deduplicates pcs-win-0 which had 2 tags
assert.equal(mTag.colTotals["put-credit-spread"].n, 6);

// 4. Symbol top-N + Other bucketing
const mSym = buildPivotMatrix(trades, {{ rowDim: "symbol", colDim: "vix", metric: "gross_pnl", maxSymbols: 2 }});
assert.deepEqual(mSym.rows.map((r) => r.key), ["SPY", "QQQ", "__other__"]);
assert.equal(mSym.rowTotals["__other__"].n, 2);
assert.deepEqual(mSym.cols.map((c) => c.key), ["<15", "15-20", "20-25", "25+"]);

// 5. Weekday x Hold natural ordering
const mWh = buildPivotMatrix(trades, {{ rowDim: "weekday", colDim: "hold", metric: "expectancy" }});
assert.deepEqual(mWh.rows.map((r) => r.key), ["Mon", "Tue", "Wed", "Fri"]);
assert.deepEqual(mWh.cols.map((c) => c.key), ["0-1d", "2-5d", "6-14d"]);

// 6. Cross-filter patch generation
const p1 = cellGlobalFilterPatch("strategy", "put-credit-spread", "dte", "22-45");
assert.equal(p1.supported, true);
assert.deepEqual(p1.patch, {{ strategy: "put-credit-spread", dte: "22-45" }});

const p2 = cellGlobalFilterPatch("symbol", "__other__", "weekday", "Mon");
assert.equal(p2.supported, false);
assert.deepEqual(p2.patch, {{}});

const p3 = cellGlobalFilterPatch("tag", "earnings", "vix", "20-25");
assert.equal(p3.supported, true);
assert.deepEqual(p3.patch, {{ q: "earnings", vix: "20-25" }});

const p4 = cellGlobalFilterPatch("tag", "__untagged__", "hold", "2-5d");
assert.equal(p4.supported, false);

// 7. Deterministic seeded bootstrap CIs
const ciThin = computeBootstrapCI(icCell.trades);
assert.equal(ciThin.sufficient, false);
assert.equal(ciThin.n, 2);
assert.equal(ciThin.expectancy.lower, null);
assert.equal(ciThin.profitFactor.upper, null);

const ci1 = computeBootstrapCI(trades, {{ iterations: 500, confidence: 0.95, seed: 424242 }});
const ci2 = computeBootstrapCI(trades, {{ iterations: 500, confidence: 0.95, seed: 424242 }});
assert.equal(ci1.sufficient, true);
assert.equal(ci1.n, 8);
assert.equal(ci1.expectancy.lower, ci2.expectancy.lower);
assert.equal(ci1.expectancy.upper, ci2.expectancy.upper);
assert.equal(ci1.profitFactor.lower, ci2.profitFactor.lower);
assert.equal(ci1.profitFactor.upper, ci2.profitFactor.upper);
assert.ok(ci1.expectancy.lower <= ci1.expectancy.point && ci1.expectancy.point <= ci1.expectancy.upper);
assert.ok(ci1.profitFactor.lower <= ci1.profitFactor.point && ci1.profitFactor.point <= ci1.profitFactor.upper);

// All-win bootstrap produces Infinity profit factor without NaN
const allWins = trades.filter((t) => (t.gross_pnl || 0) > 0);
const ciWins = computeBootstrapCI(allWins, {{ iterations: 200, seed: 99 }});
assert.equal(ciWins.sufficient, true);
assert.equal(ciWins.profitFactor.point, Infinity);
assert.equal(ciWins.profitFactor.lower, Infinity);
assert.equal(ciWins.profitFactor.upper, Infinity);

console.log("OK");
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "OK"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_workspace_es_modules_exits_and_returns_analytics():
    state_url = (WORKSPACE_DIR / "js" / "state.js").as_uri()
    script = f"""
import assert from "node:assert/strict";
import {{
  ALLOWED_TABS,
  classifyExitOutcome,
  computeCapitalEfficiency,
  computeCaptureHoldScatter,
  computeExitBreakdown,
  computeFeeDragSummary,
  computeProfitCaptureHistogram,
  computeRMultipleHistogram,
  readFiltersFromUrl,
  tradeProfitCapture,
}} from {json.dumps(state_url)};

assert.equal(ALLOWED_TABS.has("exits"), true);
const parsed = readFiltersFromUrl("?tab=exits&strategy=iron-condor");
assert.equal(parsed.tab, "exits");
assert.equal(parsed.strategy, "iron-condor");

const trades = [
  {{
    trade_id: "early-win", symbol: "SPY", strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-05-01T14:00:00Z", closed_at: "2026-05-11T15:00:00Z",
    quantity: 2, dte_at_entry: 30, dte_at_close: 20, hold_days: 10,
    gross_pnl: 150, pnl_per_day: 15, premium_capture: 0.5, pnl_pct_of_max: 0.5,
    max_risk: 300, r_multiple: 0.5, return_on_risk_pct: 50,
    fees: {{ total: 5.0 }}, fee_match_status: "verified", after_cost_pnl: 145.0,
  }},
  {{
    trade_id: "expiry-win", symbol: "QQQ", strategy_type: "iron-condor", status: "EXPIRED",
    opened_at: "2026-05-01T14:00:00Z", closed_at: "2026-05-21T20:00:00Z",
    quantity: 1, dte_at_entry: 20, dte_at_close: 0, hold_days: 20,
    gross_pnl: 200, pnl_per_day: 10, premium_capture: 1.0, pnl_pct_of_max: 1.0,
    max_risk: 400, r_multiple: 0.5, return_on_risk_pct: 50,
    fees: null, fee_match_status: "unmatched", after_cost_pnl: null,
  }},
  {{
    trade_id: "fee-flipped", symbol: "IWM", strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-05-10T14:00:00Z", closed_at: "2026-05-12T15:00:00Z",
    quantity: 1, dte_at_entry: 14, dte_at_close: 12, hold_days: 2,
    gross_pnl: 2.0, pnl_per_day: 1.0, premium_capture: null, pnl_pct_of_max: 0.04,
    max_risk: 100, r_multiple: 0.02, return_on_risk_pct: 2,
    fees: {{ total: 3.5 }}, fee_match_status: "verified", after_cost_pnl: -1.5,
  }},
  {{
    trade_id: "loss-trade", symbol: "AAPL", strategy_type: "iron-condor", status: "CLOSED",
    opened_at: "2026-05-02T14:00:00Z", closed_at: "2026-05-06T15:00:00Z",
    quantity: 1, dte_at_entry: 25, dte_at_close: 21, hold_days: 4,
    gross_pnl: -120, pnl_per_day: -30, premium_capture: -0.6, pnl_pct_of_max: -0.6,
    max_risk: 200, r_multiple: -0.6, return_on_risk_pct: -60,
    fees: {{ total: 4.0 }}, fee_match_status: "verified", after_cost_pnl: -124.0,
  }},
  {{
    trade_id: "open-trade", symbol: "MSFT", strategy_type: "put-credit-spread", status: "OPEN",
    opened_at: "2026-05-22T14:00:00Z", closed_at: null,
    quantity: 1, dte_at_entry: 30, dte_at_close: null, hold_days: null,
    gross_pnl: null, pnl_per_day: null, premium_capture: null, pnl_pct_of_max: null,
    max_risk: 300, r_multiple: null, return_on_risk_pct: null,
    fees: null, fee_match_status: "unmatched", after_cost_pnl: null,
  }},
];

assert.equal(tradeProfitCapture(trades[0]), 0.5);
assert.equal(tradeProfitCapture(trades[2]), 0.04);
assert.equal(tradeProfitCapture(trades[4]), null);

assert.equal(classifyExitOutcome(trades[0]), "early");
assert.equal(classifyExitOutcome(trades[1]), "expiry");
assert.equal(classifyExitOutcome(trades[3]), "loss");
assert.equal(classifyExitOutcome(trades[4]), null);

const breakdown = computeExitBreakdown(trades);
assert.equal(breakdown.totalRealised, 4);
const early = breakdown.rows.find((r) => r.key === "early");
const expiry = breakdown.rows.find((r) => r.key === "expiry");
const loss = breakdown.rows.find((r) => r.key === "loss");
assert.equal(early.count, 2);
assert.equal(early.grossNet, 152);
assert.equal(early.avgHoldDays, 6);
assert.equal(expiry.count, 1);
assert.equal(expiry.grossNet, 200);
assert.equal(loss.count, 1);
assert.equal(loss.grossNet, -120);

const capHist = computeProfitCaptureHistogram(trades);
assert.equal(capHist.sample, 4);
assert.equal(capHist.eligible, 4);
assert.equal(capHist.buckets.find((b) => b.key === "neg").count, 1);
assert.equal(capHist.buckets.find((b) => b.key === "0-25").count, 1);
assert.equal(capHist.buckets.find((b) => b.key === "50-75").count, 1);
assert.equal(capHist.buckets.find((b) => b.key === "100+").count, 1);

const scatter = computeCaptureHoldScatter(trades);
assert.equal(scatter.length, 4);
assert.equal(scatter[0].trade_id, "fee-flipped");
assert.equal(scatter[3].trade_id, "expiry-win");

const rHist = computeRMultipleHistogram(trades);
assert.equal(rHist.sample, 4);
assert.equal(rHist.buckets.find((b) => b.key === "-1to-0.5").count, 1);
assert.equal(rHist.buckets.find((b) => b.key === "0to0.25").count, 1);
assert.equal(rHist.buckets.find((b) => b.key === "0.5to1").count, 2);

const eff = computeCapitalEfficiency(trades);
assert.equal(eff.sample, 4);
assert.equal(eff.byStrategy[0].key, "put-credit-spread");
assert.equal(eff.byStrategy[0].avgPnlPerDay, 8);
assert.equal(eff.byStrategy[1].key, "iron-condor");
assert.equal(eff.byStrategy[1].avgPnlPerDay, -10);

const feeDrag = computeFeeDragSummary(trades);
assert.equal(feeDrag.verifiedCount, 3);
assert.equal(feeDrag.eligibleCount, 4);
assert.equal(feeDrag.unmatchedCount, 1);
assert.equal(feeDrag.totalFees, 12.5);
assert.equal(feeDrag.totalContracts, 4);
assert.equal(feeDrag.feesPerContract, 3.125);
assert.equal(feeDrag.verifiedGrossNet, 32);
assert.equal(feeDrag.verifiedAfterCostNet, 19.5);
assert.equal(feeDrag.flippedTrades.length, 1);
assert.equal(feeDrag.flippedTrades[0].trade_id, "fee-flipped");
console.log("OK");
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "OK"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_workspace_es_modules_pivot_explorer_and_bootstrap():
    state_url = (WORKSPACE_DIR / "js" / "state.js").as_uri()
    pivot_url = (WORKSPACE_DIR / "js" / "pivot.js").as_uri()
    script = f"""
import assert from "node:assert/strict";
import {{ ALLOWED_TABS, readFiltersFromUrl }} from {json.dumps(state_url)};
import {{
  buildPivotMatrix,
  cellGlobalFilterPatch,
  computeBootstrapCI,
  entryWeekdayBucket,
  formatPivotMetric,
  holdPeriodBucket,
  pivotCellKey,
  thinSampleLevel,
}} from {json.dumps(pivot_url)};

// URL tab state
assert.equal(ALLOWED_TABS.has("explore"), true);
const parsed = readFiltersFromUrl("?tab=explore&vix=15-20&dte=22-45");
assert.equal(parsed.tab, "explore");
assert.equal(parsed.vix, "15-20");
assert.equal(parsed.dte, "22-45");

// Bucketing helpers
assert.equal(entryWeekdayBucket("2026-05-04T14:00:00Z"), "Mon");
assert.equal(entryWeekdayBucket("2026-05-05T14:00:00Z"), "Tue");
assert.equal(entryWeekdayBucket("2026-05-06T14:00:00Z"), "Wed");
assert.equal(entryWeekdayBucket("2026-05-07T14:00:00Z"), "Thu");
assert.equal(entryWeekdayBucket("2026-05-08T14:00:00Z"), "Fri");
assert.equal(entryWeekdayBucket(null), "Unknown");

assert.equal(holdPeriodBucket(0), "0-1d");
assert.equal(holdPeriodBucket(1), "0-1d");
assert.equal(holdPeriodBucket(5), "2-5d");
assert.equal(holdPeriodBucket(14), "6-14d");
assert.equal(holdPeriodBucket(21), "15-30d");
assert.equal(holdPeriodBucket(45), "31+d");
assert.equal(holdPeriodBucket(null), "Unknown");

assert.equal(thinSampleLevel(0), "empty");
assert.equal(thinSampleLevel(4), "critical");
assert.equal(thinSampleLevel(5), "warn");
assert.equal(thinSampleLevel(9), "warn");
assert.equal(thinSampleLevel(10), "ok");

// Build synthetic trades spanning multiple dimensions
const trades = [
  // 6 put-credit-spread trades in 22-45 DTE (5 wins, 1 loss) -> warn sample (n=6)
  ...Array.from({{ length: 5 }}, (_, i) => ({{
    trade_id: `pcs-win-${{i}}`, symbol: i < 3 ? "SPY" : "QQQ",
    strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-05-04T14:00:00Z", closed_at: `2026-05-${{String(10 + i).padStart(2, "0")}}T15:00:00Z`,
    dte_at_entry: 30, hold_days: 6 + i, gross_pnl: 100 + i * 10,
    r_multiple: 0.25 + i * 0.05, entry_vix_regime: "15-20",
    tags: i === 0 ? ["core", "high-iv"] : ["core"],
  }})),
  {{
    trade_id: "pcs-loss-0", symbol: "SPY",
    strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-05-05T14:00:00Z", closed_at: "2026-05-08T15:00:00Z",
    dte_at_entry: 28, hold_days: 3, gross_pnl: -150,
    r_multiple: -0.5, entry_vix_regime: "20-25",
    tags: ["earnings"],
  }},
  // 2 iron-condor trades in 8-21 DTE -> critical thin sample (n=2)
  {{
    trade_id: "ic-1", symbol: "IWM",
    strategy_type: "iron-condor", status: "EXPIRED",
    opened_at: "2026-05-06T14:00:00Z", closed_at: "2026-05-20T20:00:00Z",
    dte_at_entry: 14, hold_days: 14, gross_pnl: 200,
    r_multiple: 0.4, entry_vix_regime: "<15",
    tags: [],
  }},
  {{
    trade_id: "ic-2", symbol: "AAPL",
    strategy_type: "iron-condor", status: "CLOSED",
    opened_at: "2026-05-08T14:00:00Z", closed_at: "2026-05-09T15:00:00Z",
    dte_at_entry: 18, hold_days: 1, gross_pnl: -80,
    r_multiple: -0.2, entry_vix_regime: "25+",
    tags: ["high-iv"],
  }},
  // Open trade should be excluded from realised pivot cells
  {{
    trade_id: "open-1", symbol: "MSFT",
    strategy_type: "iron-condor", status: "OPEN",
    opened_at: "2026-05-21T14:00:00Z", closed_at: null,
    dte_at_entry: 35, hold_days: null, gross_pnl: null,
    r_multiple: null, entry_vix_regime: "15-20",
    tags: ["core"],
  }},
];

// 1. Strategy x DTE matrix
const mExp = buildPivotMatrix(trades, {{ rowDim: "strategy", colDim: "dte", metric: "expectancy" }});
assert.equal(mExp.grandTotal.n, 8);
assert.equal(mExp.grandTotal.grossNet, 570);
assert.deepEqual(mExp.cols.map((c) => c.key), ["8-21", "22-45"]);
assert.deepEqual(mExp.rows.map((r) => r.key), ["put-credit-spread", "iron-condor"]);

const pcsCell = mExp.cells[pivotCellKey("put-credit-spread", "22-45")];
assert.equal(pcsCell.n, 6);
assert.equal(pcsCell.thinLevel, "warn");
assert.equal(pcsCell.grossNet, 450);
assert.equal(pcsCell.expectancy, 75);
assert.equal(pcsCell.profitFactor, 600 / 150);

const icCell = mExp.cells[pivotCellKey("iron-condor", "8-21")];
assert.equal(icCell.n, 2);
assert.equal(icCell.thinLevel, "critical");
assert.equal(icCell.grossNet, 120);
assert.equal(icCell.expectancy, 60);

const emptyCell = mExp.cells[pivotCellKey("put-credit-spread", "8-21")];
assert.equal(emptyCell.n, 0);
assert.equal(emptyCell.thinLevel, "empty");

// 2. Metric switching (win_rate, profit_factor, avg_r, gross_pnl)
const mWr = buildPivotMatrix(trades, {{ rowDim: "strategy", colDim: "dte", metric: "win_rate" }});
assert.equal(mWr.cells[pivotCellKey("put-credit-spread", "22-45")].metricValue, 5 / 6);
assert.equal(formatPivotMetric("win_rate", 0.5), "50%");

const mPf = buildPivotMatrix(trades, {{ rowDim: "strategy", colDim: "dte", metric: "profit_factor" }});
assert.equal(mPf.cells[pivotCellKey("put-credit-spread", "22-45")].metricValue, 4);
assert.equal(formatPivotMetric("profit_factor", Infinity), "∞");

const mR = buildPivotMatrix(trades, {{ rowDim: "strategy", colDim: "dte", metric: "avg_r" }});
assert.ok(Math.abs(mR.cells[pivotCellKey("iron-condor", "8-21")].metricValue - 0.1) < 1e-9);

// 3. Tag multi-valued dimension & deduplicated totals
const mTag = buildPivotMatrix(trades, {{ rowDim: "tag", colDim: "strategy", metric: "gross_pnl" }});
assert.equal(mTag.isMultiValued, true);
assert.equal(mTag.cells[pivotCellKey("core", "put-credit-spread")].n, 5);
assert.equal(mTag.cells[pivotCellKey("high-iv", "put-credit-spread")].n, 1);
assert.equal(mTag.cells[pivotCellKey("__untagged__", "iron-condor")].n, 1);
// Column total for put-credit-spread deduplicates pcs-win-0 which had 2 tags
assert.equal(mTag.colTotals["put-credit-spread"].n, 6);

// 4. Symbol top-N + Other bucketing
const mSym = buildPivotMatrix(trades, {{ rowDim: "symbol", colDim: "vix", metric: "gross_pnl", maxSymbols: 2 }});
assert.deepEqual(mSym.rows.map((r) => r.key), ["SPY", "QQQ", "__other__"]);
assert.equal(mSym.rowTotals["__other__"].n, 2);
assert.deepEqual(mSym.cols.map((c) => c.key), ["<15", "15-20", "20-25", "25+"]);

// 5. Weekday x Hold natural ordering
const mWh = buildPivotMatrix(trades, {{ rowDim: "weekday", colDim: "hold", metric: "expectancy" }});
assert.deepEqual(mWh.rows.map((r) => r.key), ["Mon", "Tue", "Wed", "Fri"]);
assert.deepEqual(mWh.cols.map((c) => c.key), ["0-1d", "2-5d", "6-14d"]);

// 6. Cross-filter patch generation
const p1 = cellGlobalFilterPatch("strategy", "put-credit-spread", "dte", "22-45");
assert.equal(p1.supported, true);
assert.deepEqual(p1.patch, {{ strategy: "put-credit-spread", dte: "22-45" }});

const p2 = cellGlobalFilterPatch("symbol", "__other__", "weekday", "Mon");
assert.equal(p2.supported, false);
assert.deepEqual(p2.patch, {{}});

const p3 = cellGlobalFilterPatch("tag", "earnings", "vix", "20-25");
assert.equal(p3.supported, true);
assert.deepEqual(p3.patch, {{ q: "earnings", vix: "20-25" }});

const p4 = cellGlobalFilterPatch("tag", "__untagged__", "hold", "2-5d");
assert.equal(p4.supported, false);

// 7. Deterministic seeded bootstrap CIs
const ciThin = computeBootstrapCI(icCell.trades);
assert.equal(ciThin.sufficient, false);
assert.equal(ciThin.n, 2);
assert.equal(ciThin.expectancy.lower, null);
assert.equal(ciThin.profitFactor.upper, null);

const ci1 = computeBootstrapCI(trades, {{ iterations: 500, confidence: 0.95, seed: 424242 }});
const ci2 = computeBootstrapCI(trades, {{ iterations: 500, confidence: 0.95, seed: 424242 }});
assert.equal(ci1.sufficient, true);
assert.equal(ci1.n, 8);
assert.equal(ci1.expectancy.lower, ci2.expectancy.lower);
assert.equal(ci1.expectancy.upper, ci2.expectancy.upper);
assert.equal(ci1.profitFactor.lower, ci2.profitFactor.lower);
assert.equal(ci1.profitFactor.upper, ci2.profitFactor.upper);
assert.ok(ci1.expectancy.lower <= ci1.expectancy.point && ci1.expectancy.point <= ci1.expectancy.upper);
assert.ok(ci1.profitFactor.lower <= ci1.profitFactor.point && ci1.profitFactor.point <= ci1.profitFactor.upper);

// All-win bootstrap produces Infinity profit factor without NaN
const allWins = trades.filter((t) => (t.gross_pnl || 0) > 0);
const ciWins = computeBootstrapCI(allWins, {{ iterations: 200, seed: 99 }});
assert.equal(ciWins.sufficient, true);
assert.equal(ciWins.profitFactor.point, Infinity);
assert.equal(ciWins.profitFactor.lower, Infinity);
assert.equal(ciWins.profitFactor.upper, Infinity);

console.log("OK");
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "OK"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_workspace_es_modules_risk_and_account_analytics():
    state_url = (WORKSPACE_DIR / "js" / "state.js").as_uri()
    risk_url = (WORKSPACE_DIR / "js" / "risk.js").as_uri()
    script = f"""
import assert from "node:assert/strict";
import {{ ALLOWED_TABS, readFiltersFromUrl }} from {json.dumps(state_url)};
import {{
  biasLabel,
  computeDrawdownAndNlvSeries,
  computeEntryHourBreakdown,
  computeOpenExposureConcentration,
  computePostLossSizing,
  computeRollChainComparison,
  computeRollingExpectancy,
  expiryWeekBucket,
}} from {json.dumps(risk_url)};

// 1. URL tab state for ?tab=risk
assert.equal(ALLOWED_TABS.has("risk"), true);
const parsed = readFiltersFromUrl("?tab=risk&symbol=SPY&status=open");
assert.equal(parsed.tab, "risk");
assert.equal(parsed.symbol, "SPY");
assert.equal(parsed.status, "open");

// 2. Roll-chain comparison
const trades = [
  {{
    trade_id: "t1", symbol: "SPY", strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-04-01T14:00:00Z", closed_at: "2026-04-05T15:00:00Z",
    expiration: "2026-04-17", hold_days: 4, gross_pnl: 100, max_risk: 300,
    is_rolled: false, roll_count: 0, adjustment_pnl: null, entry_hour_utc: 14, directional_bias: "bullish",
  }},
  {{
    trade_id: "t2", symbol: "QQQ", strategy_type: "iron-condor", status: "CLOSED",
    opened_at: "2026-04-06T15:00:00Z", closed_at: "2026-04-12T15:00:00Z",
    expiration: "2026-04-24", hold_days: 6, gross_pnl: -200, max_risk: 400,
    is_rolled: true, roll_count: 2, adjustment_pnl: -40, entry_hour_utc: 15, directional_bias: "neutral",
  }},
  {{
    trade_id: "t3", symbol: "IWM", strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-04-13T14:30:00Z", closed_at: "2026-04-18T15:00:00Z",
    expiration: "2026-05-01", hold_days: 5, gross_pnl: 120, max_risk: 600,
    is_rolled: true, roll_count: 1, adjustment_pnl: 25, entry_hour_utc: 14, directional_bias: "bullish",
  }},
  {{
    trade_id: "t4", symbol: "SPY", strategy_type: "call-credit-spread", status: "CLOSED",
    opened_at: "2026-04-19T16:00:00Z", closed_at: "2026-04-22T15:00:00Z",
    expiration: "2026-05-01", hold_days: 3, gross_pnl: 150, max_risk: 350,
    is_rolled: false, roll_count: 0, adjustment_pnl: null, entry_hour_utc: null, directional_bias: "bearish",
  }},
  {{
    trade_id: "t5", symbol: "AAPL", strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-04-23T15:00:00Z", closed_at: "2026-04-28T15:00:00Z",
    expiration: "2026-05-15", hold_days: 5, gross_pnl: -50, max_risk: 250,
    is_rolled: false, roll_count: 0, adjustment_pnl: null, entry_hour_utc: 15, directional_bias: "bullish",
  }},
  {{
    trade_id: "open-1", symbol: "SPY", strategy_type: "put-credit-spread", status: "OPEN",
    opened_at: "2026-04-29T14:00:00Z", closed_at: null,
    expiration: "2026-05-15", hold_days: null, gross_pnl: null, max_risk: 500,
    is_rolled: false, roll_count: 0, adjustment_pnl: null, entry_hour_utc: 14, directional_bias: "bullish",
  }},
  {{
    trade_id: "open-2", symbol: "QQQ", strategy_type: "iron-condor", status: "OPEN",
    opened_at: "2026-04-29T15:00:00Z", closed_at: null,
    expiration: "2026-05-22", hold_days: null, gross_pnl: null, max_risk: 300,
    is_rolled: false, roll_count: 0, adjustment_pnl: null, entry_hour_utc: 15, directional_bias: "neutral",
  }},
  {{
    trade_id: "open-3", symbol: "SPY", strategy_type: "short-put", status: "OPEN",
    opened_at: "2026-04-29T16:00:00Z", closed_at: null,
    expiration: "2026-05-15", hold_days: null, gross_pnl: null, max_risk: null,
    is_rolled: false, roll_count: 0, adjustment_pnl: null, entry_hour_utc: 16, directional_bias: "bullish",
  }},
];

const rollComp = computeRollChainComparison(trades);
assert.equal(rollComp.totalRealised, 5);
assert.equal(rollComp.rolled.count, 2);
assert.equal(rollComp.rolled.grossNet, -80);
assert.equal(rollComp.rolled.winRate, 0.5);
assert.equal(rollComp.rolled.avgPnl, -40);
assert.equal(rollComp.rolled.totalRollEvents, 3);
assert.equal(rollComp.rolled.totalAdjustmentPnl, -15);
assert.equal(rollComp.nonRolled.count, 3);
assert.equal(rollComp.nonRolled.grossNet, 200);
assert.equal(rollComp.rolledTrades.length, 2);
assert.equal(rollComp.rolledTrades[0].trade_id, "t3");

// 3. Rolling expectancy & win rate
const tooFew = computeRollingExpectancy(trades.slice(0, 4));
assert.equal(tooFew.sufficient, false);
assert.equal(tooFew.points.length, 0);

const roll5 = computeRollingExpectancy(trades);
assert.equal(roll5.sufficient, true);
assert.equal(roll5.windowSize, 5);
assert.equal(roll5.isAdaptive, true);
assert.equal(roll5.points.length, 1);
assert.equal(roll5.points[0].expectancy, 24);
assert.equal(roll5.points[0].winRate, 0.6);

const manyTrades = Array.from({{ length: 32 }}, (_, i) => ({{
  trade_id: `m-${{String(i).padStart(2, "0")}}`,
  symbol: "SPY",
  strategy_type: "put-credit-spread",
  status: "CLOSED",
  opened_at: `2026-01-${{String((i % 28) + 1).padStart(2, "0")}}T14:00:00Z`,
  closed_at: `2026-02-${{String((i % 28) + 1).padStart(2, "0")}}T15:00:00Z`,
  gross_pnl: i % 2 === 0 ? 100 : -50,
}}));
const roll30 = computeRollingExpectancy(manyTrades);
assert.equal(roll30.sufficient, true);
assert.equal(roll30.windowSize, 30);
assert.equal(roll30.isAdaptive, false);
assert.equal(roll30.points.length, 3);
assert.equal(roll30.points[0].expectancy, 25);
assert.equal(roll30.points[0].winRate, 0.5);

// 4. Post-loss sizing
const sizing = computePostLossSizing(trades);
assert.equal(sizing.afterLoss.n, 3);
assert.ok(Math.abs(sizing.afterLoss.avgRisk - 466.67) < 0.01);
assert.equal(sizing.afterWin.n, 3);
assert.ok(Math.abs(sizing.afterWin.avgRisk - 333.33) < 0.01);
assert.ok(sizing.deltaRisk > 130);
assert.ok(sizing.ratio > 1.3);

// 5. Entry hour (UTC) breakdown
const hours = computeEntryHourBreakdown(trades);
assert.equal(hours.sample, 4);
assert.equal(hours.unknownCount, 1);
assert.deepEqual(hours.hours.map((h) => h.hour), [14, 15]);
assert.equal(hours.hours[0].n, 2);
assert.equal(hours.hours[0].grossNet, 220);
assert.equal(hours.hours[0].winRate, 1);
assert.equal(hours.hours[1].n, 2);
assert.equal(hours.hours[1].grossNet, -250);
assert.equal(hours.hours[1].winRate, 0);

// 6. Account NLV vs Realised P/L & Drawdown Duration/Recovery
const snapshots = [
  {{ snapshot_date: "2026-04-01", net_liquidating_value: 25000 }},
  {{ snapshot_date: "2026-04-15", net_liquidating_value: 24800 }},
  {{ snapshot_date: "2026-04-28", net_liquidating_value: 26000 }},
];
const ddNlv = computeDrawdownAndNlvSeries(trades, snapshots);
assert.equal(ddNlv.realisedCount, 5);
assert.equal(ddNlv.cumRealisedPnl, 120);
assert.equal(ddNlv.maxDd, -200);
assert.equal(ddNlv.maxDdDate, "2026-04-12");
assert.equal(ddNlv.longestDdDays, 17);
assert.equal(ddNlv.currentDd, -50);
assert.equal(ddNlv.currentDdDays, 6);
assert.equal(ddNlv.isRecovered, false);
assert.equal(ddNlv.hasNlv, true);
assert.equal(ddNlv.latestNlv, 26000);
assert.equal(ddNlv.nlvDelta, 1000);

// 7. Open exposure concentration
assert.equal(expiryWeekBucket("2026-05-15").key, "2026-05-11");
assert.equal(biasLabel("bullish"), "Bullish");
const exposure = computeOpenExposureConcentration(trades, ddNlv.latestNlv);
assert.equal(exposure.openCount, 3);
assert.equal(exposure.knownRiskCount, 2);
assert.equal(exposure.unknownRiskCount, 1);
assert.equal(exposure.totalKnownRisk, 800);
assert.ok(Math.abs(exposure.totalRiskPctNlv - 800 / 26000) < 1e-9);
assert.deepEqual(exposure.bySymbol.map((s) => s.key), ["SPY", "QQQ"]);
assert.equal(exposure.bySymbol[0].knownRisk, 500);
assert.equal(exposure.bySymbol[0].unknownRiskCount, 1);
assert.deepEqual(exposure.byExpiryWeek.map((w) => w.key), ["2026-05-11", "2026-05-18"]);
assert.deepEqual(exposure.byDirectionalBias.map((b) => b.key), ["bullish", "neutral"]);
assert.equal(exposure.openTrades[0].trade_id, "open-1");

console.log("OK");
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "OK"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_workspace_es_modules_risk_review_regressions():
    risk_url = (WORKSPACE_DIR / "js" / "risk.js").as_uri()
    script = f"""
import assert from "node:assert/strict";
import {{
  computeDrawdownAndNlvSeries,
  computeOpenExposureConcentration,
  computePostLossSizing,
  computeRollChainComparison,
  isActiveOpenTrade,
  sortByCloseAsc,
}} from {json.dumps(risk_url)};

// 1. Open exposure excludes [POSSIBLE-ADJUSTMENT] and [ADJ-PNL-UNKNOWN] rows
const openFixture = [
  {{ trade_id: "active-1", symbol: "SPY", strategy_type: "put-credit-spread", status: "OPEN", max_risk: 400, expiration: "2026-06-19", directional_bias: "bullish", tags: ["[OTHER-TRADES]"] }},
  {{ trade_id: "excluded-1", symbol: "SPY", strategy_type: "put-credit-spread", status: "OPEN", max_risk: 400, expiration: "2026-06-19", directional_bias: "bullish", tags: ["[OTHER-TRADES]", "[POSSIBLE-ADJUSTMENT]"] }},
  {{ trade_id: "excluded-2", symbol: "QQQ", strategy_type: "iron-condor", status: "ADJUSTED", max_risk: 300, expiration: "2026-06-19", directional_bias: "neutral", tags: ["[ADJ-PNL-UNKNOWN]"] }},
  {{ trade_id: "active-2", symbol: "QQQ", strategy_type: "iron-condor", status: "REVIEW", max_risk: 250, expiration: "2026-06-19", directional_bias: "neutral", tags: ["[ADJUSTMENT-PNL-UNKNOWN]"] }},
];
assert.equal(isActiveOpenTrade(openFixture[0]), true);
assert.equal(isActiveOpenTrade(openFixture[1]), false);
assert.equal(isActiveOpenTrade(openFixture[2]), false);
assert.equal(isActiveOpenTrade(openFixture[3]), true);
const exp = computeOpenExposureConcentration(openFixture, 20000);
assert.equal(exp.openCount, 2);
assert.equal(exp.totalKnownRisk, 650);
assert.deepEqual(exp.openTrades.map((t) => t.trade_id), ["active-1", "active-2"]);

// 2. Timezone-normalized sorting and post-loss sizing (no future-loss pairing)
const tzTrades = [
  {{ trade_id: "early-win", status: "CLOSED", opened_at: "2026-04-08T14:00:00Z", closed_at: "2026-04-09T15:00:00Z", gross_pnl: 100, max_risk: 300 }},
  // Closes at 10:00-05:00 == 15:00Z (1 hour AFTER entry-at-14z!)
  {{ trade_id: "later-loss", status: "CLOSED", opened_at: "2026-04-09T16:00:00Z", closed_at: "2026-04-10T10:00:00-05:00", gross_pnl: -200, max_risk: 350 }},
  {{ trade_id: "entry-at-14z", status: "CLOSED", opened_at: "2026-04-10T14:00:00Z", closed_at: "2026-04-10T14:30:00Z", gross_pnl: 50, max_risk: 500 }},
  // Date-only close on 2026-04-12 must not pair with same-day entry 2026-04-12T15:00:00Z
  {{ trade_id: "date-only-loss", status: "CLOSED", opened_at: "2026-04-11", closed_at: "2026-04-12", gross_pnl: -120, max_risk: 200 }},
  {{ trade_id: "same-day-entry", status: "OPEN", opened_at: "2026-04-12T15:00:00Z", closed_at: null, gross_pnl: null, max_risk: 700 }},
  {{ trade_id: "next-day-entry", status: "OPEN", opened_at: "2026-04-13T14:00:00Z", closed_at: null, gross_pnl: null, max_risk: 800 }},
];
// Close order: early-win (Apr 9), entry-at-14z (14:30Z), later-loss (15:00Z), date-only-loss (Apr 12)
const orderedIds = sortByCloseAsc(tzTrades.filter((t) => t.status === "CLOSED")).map((t) => t.trade_id);
assert.deepEqual(orderedIds, ["early-win", "entry-at-14z", "later-loss", "date-only-loss"]);

// entry-at-14z (500) pairs with early-win (+100), NOT later-loss (15:00Z)!
// same-day-entry (700) on Apr 12 pairs with later-loss (-200 on Apr 10), NOT date-only-loss (Apr 12).
// next-day-entry (800) on Apr 13 pairs with date-only-loss (-120 on Apr 12).
const tzSizing = computePostLossSizing(
  [tzTrades[2], tzTrades[4], tzTrades[5]],
  tzTrades
);
assert.equal(tzSizing.referenceScope, "account");
assert.equal(tzSizing.afterWin.n, 1);
assert.equal(tzSizing.afterWin.avgRisk, 500);
assert.equal(tzSizing.afterLoss.n, 2);
assert.equal(tzSizing.afterLoss.avgRisk, 750);

// 3. Roll-chain nonRolledLosses ("took-the-loss") & partial adjustment P/L coverage
const rollFixture = [
  {{ trade_id: "r1", status: "CLOSED", closed_at: "2026-04-05T15:00:00Z", gross_pnl: -100, is_rolled: true, roll_count: 2, adjustment_pnl: -30, adjustment_pnl_known_count: 1 }},
  {{ trade_id: "nr-win", status: "CLOSED", closed_at: "2026-04-06T15:00:00Z", gross_pnl: 150, is_rolled: false, roll_count: 0, adjustment_pnl: null }},
  {{ trade_id: "nr-loss", status: "CLOSED", closed_at: "2026-04-07T15:00:00Z", gross_pnl: -80, is_rolled: false, roll_count: 0, adjustment_pnl: null }},
];
const rc = computeRollChainComparison(rollFixture);
assert.equal(rc.rolled.totalRollEvents, 2);
assert.equal(rc.rolled.knownAdjustmentEventCount, 1);
assert.equal(rc.rolled.avgPnlPerAdjustment, -30);
assert.equal(rc.nonRolledLosses.count, 1);
assert.equal(rc.nonRolledLosses.grossNet, -80);
assert.equal(rc.nonRolledLosses.avgPnl, -80);

// 4. Unrecovered drawdown duration measures through latest NLV snapshot / reporting date
const ddTrades = [
  {{ trade_id: "d1", status: "CLOSED", closed_at: "2026-03-05T15:00:00Z", gross_pnl: -250 }},
];
const ddSnaps = [
  {{ snapshot_date: "2026-03-05", net_liquidating_value: 20000 }},
  {{ snapshot_date: "2026-03-25", net_liquidating_value: 19800 }},
];
const ddRes = computeDrawdownAndNlvSeries(ddTrades, ddSnaps);
assert.equal(ddRes.isRecovered, false);
assert.equal(ddRes.reportingDate, "2026-03-25");
assert.equal(ddRes.currentDdDays, 20);
assert.equal(ddRes.longestDdDays, 20);

console.log("OK");
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "OK"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_workspace_es_modules_rule_simulator_and_reports_parity():
    from tasty.other_trades.performance import performance_yoy_bridge

    state_url = (WORKSPACE_DIR / "js" / "state.js").as_uri()
    sim_url = (WORKSPACE_DIR / "js" / "simulator.js").as_uri()
    rep_url = (WORKSPACE_DIR / "js" / "reports.js").as_uri()

    # Cross-check exact YoY bridge parity against Python performance_yoy_bridge
    py_bridge = performance_yoy_bridge(
        {"n": 3, "wins": 2, "losses": 1, "net": 150.0, "avg": 50.0, "aw": 150.0, "al": -150.0},
        {"n": 4, "wins": 3, "losses": 1, "net": 460.0, "avg": 115.0, "aw": 200.0, "al": -140.0},
    )
    assert py_bridge is not None

    script = f"""
import assert from "node:assert/strict";
import {{ ALLOWED_TABS, readFiltersFromUrl }} from {json.dumps(state_url)};
import {{
  discoverRuleOptions,
  simulateExclusionRules,
  SIMULATOR_DIMENSIONS,
  tradeMatchesRule,
}} from {json.dumps(sim_url)};
import {{
  buildPerformanceReportQuery,
  computeCloseMonthGrid,
  computeYearSummary,
  computeYoyBridge,
  discoverClosedYears,
  discoverTradeYears,
}} from {json.dumps(rep_url)};

// 1. URL tab state for simulate & reports
assert.equal(ALLOWED_TABS.has("simulate"), true);
assert.equal(ALLOWED_TABS.has("reports"), true);
assert.equal(readFiltersFromUrl("?tab=simulate&strategy=iron-condor").tab, "simulate");
assert.equal(readFiltersFromUrl("?tab=reports").tab, "reports");
assert.equal(SIMULATOR_DIMENSIONS.length, 7);

// 2. Multi-year synthetic dataset for Simulator, Close-Month Grid & YoY Bridge
const trades = [
  // 2025 closed trades: +150, +150, -150 => n=3, wins=2, losses=1, net=+150, aw=+150, al=-150
  {{
    trade_id: "y25-1", symbol: "SPY", strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2025-02-03T14:00:00Z", closed_at: "2025-02-14T16:00:00Z",
    dte_at_entry: 30, hold_days: 11, gross_pnl: 150, entry_vix_regime: "15-20", tags: ["core"]
  }},
  {{
    trade_id: "y25-2", symbol: "QQQ", strategy_type: "iron-condor", status: "CLOSED",
    opened_at: "2025-02-18T14:00:00Z", closed_at: "2025-03-05T16:00:00Z",
    dte_at_entry: 18, hold_days: 15, gross_pnl: -150, entry_vix_regime: "25+", tags: ["earnings"]
  }},
  {{
    trade_id: "y25-3", symbol: "AAPL", strategy_type: "put-credit-spread", status: "EXPIRED",
    opened_at: "2025-05-05T14:00:00Z", closed_at: "2025-05-20T16:00:00Z",
    dte_at_entry: 40, hold_days: 15, gross_pnl: 150, entry_vix_regime: "<15", tags: ["core"]
  }},
  // 2026 closed trades: +200, +200, -140, +200 => n=4, wins=3, losses=1, net=+460, aw=+200, al=-140
  {{
    trade_id: "y26-1", symbol: "SPY", strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-01-05T14:00:00Z", closed_at: "2026-01-16T16:00:00Z",
    dte_at_entry: 32, hold_days: 11, gross_pnl: 200, entry_vix_regime: "15-20", tags: ["core"]
  }},
  {{
    trade_id: "y26-2", symbol: "IWM", strategy_type: "iron-condor", status: "CLOSED",
    opened_at: "2026-01-09T14:00:00Z", closed_at: "2026-02-02T16:00:00Z",
    dte_at_entry: 5, hold_days: 24, gross_pnl: -140, entry_vix_regime: "25+", tags: ["earnings"]
  }},
  {{
    trade_id: "y26-3", symbol: "MSFT", strategy_type: "put-credit-spread", status: "CLOSED",
    opened_at: "2026-02-10T14:00:00Z", closed_at: "2026-02-24T16:00:00Z",
    dte_at_entry: 28, hold_days: 14, gross_pnl: 200, entry_vix_regime: "15-20", tags: ["core"]
  }},
  {{
    trade_id: "y26-4", symbol: "AAPL", strategy_type: "strangle", status: "CLOSED",
    opened_at: "2026-03-04T14:00:00Z", closed_at: "2026-03-10T16:00:00Z",
    dte_at_entry: 12, hold_days: 6, gross_pnl: 200, entry_vix_regime: "20-25", tags: []
  }},
  // Open trade (ignored by simulator & YoY, counted as opened in Close-Month grid)
  {{
    trade_id: "y26-open", symbol: "NVDA", strategy_type: "put-credit-spread", status: "OPEN",
    opened_at: "2026-03-15T14:00:00Z", closed_at: null,
    dte_at_entry: 35, hold_days: null, gross_pnl: null, entry_vix_regime: "15-20", tags: ["core"]
  }},
];

// Simulator rule discovery & matching
const vixOpts = discoverRuleOptions(trades, "vix");
assert.deepEqual(vixOpts.map((o) => o.key), ["<15", "15-20", "20-25", "25+"]);
assert.equal(tradeMatchesRule(trades[1], {{ dimension: "tag", value: "earnings" }}), true);
assert.equal(tradeMatchesRule(trades[0], {{ dimension: "weekday", value: "Mon" }}), true);
assert.equal(tradeMatchesRule(trades[4], {{ dimension: "dte", value: "0-7" }}), true);
assert.equal(tradeMatchesRule(trades[6], {{ dimension: "hold", value: "6-14d" }}), true);

// Exclude VIX 25+ (removes both losing iron condors: y25-2 (-150) and y26-2 (-140))
const rules = [
  {{ id: "r1", dimension: "vix", value: "25+", label: "25+", enabled: true }},
  {{ id: "r2", dimension: "strategy", value: "strangle", label: "Strangle", enabled: false }},
];
const sim = simulateExclusionRules(trades, rules);
assert.equal(sim.totalRealised, 7);
assert.equal(sim.keptCount, 5);
assert.equal(sim.excludedCount, 2);
assert.equal(sim.ruleMatchCounts.r1, 2);
assert.equal(sim.ruleMatchCounts.r2, 1);
assert.equal(sim.actualSummary.grossNet, 610);
assert.equal(sim.simulatedSummary.grossNet, 900);
assert.equal(sim.deltas.grossNet, 290);
assert.equal(sim.actualSummary.maxDd, -150);
assert.equal(sim.simulatedSummary.maxDd, 0);
assert.equal(sim.deltas.maxDd, 150);
assert.equal(sim.simulatedSummary.winRate, 1);
assert.equal(sim.simulatedSummary.pf, Infinity);
assert.equal(sim.equityComparison.length, 7);
assert.equal(sim.equityComparison[1].excluded, true);
assert.equal(sim.equityComparison[1].actualCum, 0);
assert.equal(sim.equityComparison[1].simCum, 150);
assert.deepEqual(sim.excludedTrades.map((e) => e.trade.trade_id), ["y26-2", "y25-2"]);

// Enable second rule (also excludes y26-4 strangle +200)
rules[1].enabled = true;
const sim2 = simulateExclusionRules(trades, rules);
assert.equal(sim2.keptCount, 4);
assert.equal(sim2.excludedCount, 3);
assert.equal(sim2.simulatedSummary.grossNet, 700);

// 3. Close-Month Summary Grid
assert.deepEqual(discoverTradeYears(trades), [2026, 2025]);
assert.deepEqual(discoverClosedYears(trades), [2026, 2025]);
const grid26 = computeCloseMonthGrid(trades, 2026);
assert.equal(grid26.months.length, 12);
assert.equal(grid26.months[0].monthKey, "2026-01");
assert.equal(grid26.months[0].openedCount, 2);
assert.equal(grid26.months[0].closedCount, 1);
assert.equal(grid26.months[0].grossNet, 200);
assert.equal(grid26.months[0].ytdCum, 200);
assert.equal(grid26.months[1].closedCount, 2);
assert.equal(grid26.months[1].grossNet, 60);
assert.equal(grid26.months[1].ytdCum, 260);
assert.equal(grid26.months[2].openedCount, 2); // y26-4 + y26-open
assert.equal(grid26.months[2].closedCount, 1);
assert.equal(grid26.months[2].grossNet, 200);
assert.equal(grid26.months[2].ytdCum, 460);
assert.equal(grid26.yearGrossNet, 460);
assert.equal(grid26.yearOpenedCount, 5);
assert.equal(grid26.yearClosedCount, 4);

// 4. YoY Summary & P&L Bridge exact parity with Python performance_yoy_bridge
const sum25 = computeYearSummary(trades, 2025);
const sum26 = computeYearSummary(trades, 2026);
assert.equal(sum25.n, 3);
assert.equal(sum25.net, 150);
assert.equal(sum25.al, -150);
assert.equal(sum26.n, 4);
assert.equal(sum26.net, 460);
assert.equal(sum26.al, -140);

const bridge = computeYoyBridge(sum25, sum26);
const expectedPy = {json.dumps(py_bridge)};
assert.equal(bridge.baseNet, expectedPy.base_net);
assert.equal(bridge.currNet, expectedPy.curr_net);
assert.equal(bridge.delta, expectedPy.delta);
assert.equal(bridge.volume, expectedPy.volume);
assert.equal(bridge.winRate, expectedPy.win_rate);
assert.equal(bridge.avgWin, expectedPy.avg_win);
assert.equal(bridge.avgLoss, expectedPy.avg_loss);
assert.equal(Number((bridge.baseNet + bridge.volume + bridge.winRate + bridge.avgWin + bridge.avgLoss).toFixed(2)), bridge.currNet);

// 5. buildPerformanceReportQuery safe filter mapping
const q1 = buildPerformanceReportQuery(
  {{ period: "ytd", strategy: "iron-condor", symbol: "spy", vix: "Unknown", dte: "0-7", status: "closed", q: "core" }},
  {{ fromYear: 2025, toYear: 2026 }}
);
assert.equal(q1.params.get("period"), "ytd");
assert.equal(q1.params.get("fromYear"), "2025");
assert.equal(q1.params.get("toYear"), "2026");
assert.equal(q1.params.get("strategy"), "iron-condor");
assert.equal(q1.params.get("symbol"), "SPY");
assert.equal(q1.params.get("vix"), "UNKNOWN");
assert.deepEqual(q1.params.getAll("dte"), ["0DTE", "1-7"]);
assert.equal(q1.unmapped.length, 2);
assert.equal(q1.notes.length, 1);
assert.equal(q1.notes[0].includes("entry-day close"), true);

const q2 = buildPerformanceReportQuery({{ period: "all", dte: "22-45" }});
assert.deepEqual(q2.params.getAll("dte"), []);
assert.equal(q2.unmapped.length, 1);
assert.equal(q2.notes.length, 0);

// 6. Mixed-format UTC/date-only close ordering matches legacy Python drawdown (-$200, not -$100)
const mixedOrderTrades = [
  {{ trade_id: "m-date-only", symbol: "SPY", strategy_type: "put-credit-spread", status: "CLOSED", opened_at: "2026-04-01", closed_at: "2026-04-10", gross_pnl: 100 }},
  {{ trade_id: "m-tz-early", symbol: "SPY", strategy_type: "put-credit-spread", status: "CLOSED", opened_at: "2026-04-02T14:00:00Z", closed_at: "2026-04-10T10:00:00-04:00", gross_pnl: -100 }},
  {{ trade_id: "m-utc-later", symbol: "SPY", strategy_type: "put-credit-spread", status: "CLOSED", opened_at: "2026-04-03T14:00:00Z", closed_at: "2026-04-10T15:00:00Z", gross_pnl: -100 }},
];
// UTC order: m-tz-early (14:00Z, -100), m-utc-later (15:00Z, -100 -> -200 DD), m-date-only (date-only last, +100 -> -100)
const mixedYear = computeYearSummary(mixedOrderTrades, 2026);
assert.equal(mixedYear.maxDd, -200);
const mixedSim = simulateExclusionRules(mixedOrderTrades, []);
assert.equal(mixedSim.actualSummary.maxDd, -200);
assert.deepEqual(mixedSim.equityComparison.map((p) => p.trade_id), ["m-tz-early", "m-utc-later", "m-date-only"]);

// 7. Sub-cent accumulation precision (KPI and chart endpoint both equal $0.01, no per-step rounding drift)
const tinyTrades = [
  {{ trade_id: "tiny-1", symbol: "SPY", strategy_type: "put-credit-spread", status: "CLOSED", closed_at: "2026-05-01T15:00:00Z", gross_pnl: 0.004 }},
  {{ trade_id: "tiny-2", symbol: "SPY", strategy_type: "put-credit-spread", status: "CLOSED", closed_at: "2026-05-02T15:00:00Z", gross_pnl: 0.004 }},
  {{ trade_id: "tiny-3", symbol: "SPY", strategy_type: "put-credit-spread", status: "CLOSED", closed_at: "2026-05-03T15:00:00Z", gross_pnl: 0.004 }},
];
const tinySim = simulateExclusionRules(tinyTrades, []);
assert.equal(tinySim.actualSummary.grossNet, 0.01);
assert.equal(tinySim.equityComparison[2].actualCum, 0.01);
assert.equal(tinySim.simulatedSummary.grossNet, 0.01);
assert.equal(tinySim.equityComparison[2].simCum, 0.01);

// 8. All-excluded simulator case (unavailable expectancy/PF deltas are null)
const allExcluded = simulateExclusionRules(tinyTrades, [
  {{ id: "all", dimension: "symbol", value: "SPY", label: "SPY", enabled: true }},
]);
assert.equal(allExcluded.keptCount, 0);
assert.equal(allExcluded.excludedCount, 3);
assert.equal(allExcluded.simulatedSummary.winRate, null);
assert.equal(allExcluded.simulatedSummary.expectancy, null);
assert.equal(allExcluded.simulatedSummary.pf, null);
assert.equal(allExcluded.deltas.expectancy, null);
assert.equal(allExcluded.deltas.pf, null);

console.log("OK");
"""
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "OK"
