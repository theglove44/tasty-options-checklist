from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

from tasty.dashboard_server import (
    DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER,
    DashboardSyncController,
    DashboardSyncResult,
    client_address_allowed,
    create_dashboard_server,
)


def test_dashboard_server_injects_token_and_persists_screenshot(tmp_path):
    dashboard = tmp_path / "dashboard.html"
    screenshot_dir = tmp_path / "screenshots"
    dashboard.write_text(
        f'<html data-upload-token="{DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER}">'
        '<head><meta http-equiv="refresh" content="30"></head></html>',
        encoding="utf-8",
    )
    rendered_months = []

    def render_month(value):
        rendered_months.append(value)
        return (
            f'<html data-upload-token="{DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER}">'
            f'<head><meta http-equiv="refresh" content="30"></head>{value}</html>'
        )

    server = create_dashboard_server(dashboard, screenshot_dir, 0, render_month)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    card_id = "0123456789abcdef"
    png = b"\x89PNG\r\n\x1a\nexample"
    try:
        with urllib.request.urlopen(f"{base_url}/") as response:
            page = response.read().decode("utf-8")
        assert server.upload_token in page
        assert DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER not in page
        assert 'http-equiv="refresh"' not in page

        with urllib.request.urlopen(f"{base_url}/?month=2026-07") as response:
            month_page = response.read().decode("utf-8")
        assert "2026-07" in month_page
        assert 'http-equiv="refresh"' not in month_page
        assert rendered_months == ["2026-07"]

        lookup_request = urllib.request.Request(
            f"{base_url}/api/trades/{card_id}/screenshot",
            headers={"X-Dashboard-Token": server.upload_token},
        )
        with urllib.request.urlopen(lookup_request) as response:
            assert json.loads(response.read()) == {"url": None}

        request = urllib.request.Request(
            f"{base_url}/api/trades/{card_id}/screenshot",
            data=png,
            method="POST",
            headers={"Content-Type": "image/png", "X-Dashboard-Token": server.upload_token},
        )
        with urllib.request.urlopen(request) as response:
            payload = json.loads(response.read())
        assert payload["url"].startswith(f"/trade-images/{card_id}.png?v=")
        assert (screenshot_dir / f"{card_id}.png").read_bytes() == png

        with urllib.request.urlopen(lookup_request) as response:
            lookup_payload = json.loads(response.read())
        assert lookup_payload["url"].startswith(f"/trade-images/{card_id}.png?v=")

        with urllib.request.urlopen(f"{base_url}/trade-images/{card_id}.png") as response:
            assert response.headers["Content-Type"] == "image/png"
            assert response.read() == png

        note_request = urllib.request.Request(
            f"{base_url}/api/trades/{card_id}/note",
            data=json.dumps({"note": "Waited for confirmation."}).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "X-Dashboard-Token": server.upload_token},
        )
        with urllib.request.urlopen(note_request) as response:
            assert json.loads(response.read()) == {"note": "Waited for confirmation."}
        assert (screenshot_dir / f"{card_id}.txt").read_text() == "Waited for confirmation."

        note_lookup = urllib.request.Request(
            f"{base_url}/api/trades/{card_id}/note",
            headers={"X-Dashboard-Token": server.upload_token},
        )
        with urllib.request.urlopen(note_lookup) as response:
            assert json.loads(response.read()) == {"note": "Waited for confirmation."}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_dashboard_server_rejects_upload_without_token(tmp_path):
    dashboard = tmp_path / "dashboard.html"
    dashboard.write_text("<html></html>", encoding="utf-8")
    server = create_dashboard_server(dashboard, tmp_path / "screenshots", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}/api/trades/0123456789abcdef/screenshot",
        data=b"\x89PNG\r\n\x1a\nexample",
        method="POST",
        headers={"Content-Type": "image/png"},
    )
    try:
        try:
            urllib.request.urlopen(request)
            raise AssertionError("upload unexpectedly succeeded")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        assert not (tmp_path / "screenshots").exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_dashboard_server_runs_one_background_sync_and_reports_success(tmp_path):
    dashboard = tmp_path / "dashboard.html"
    dashboard.write_text(
        f'<html data-upload-token="{DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER}"></html>',
        encoding="utf-8",
    )
    sync_started = threading.Event()
    finish_sync = threading.Event()

    def sync_dashboard():
        sync_started.set()
        finish_sync.wait(timeout=2)
        return DashboardSyncResult("success", "Journal synced and dashboard rebuilt.")

    server = create_dashboard_server(
        dashboard,
        tmp_path / "screenshots",
        0,
        sync_dashboard=sync_dashboard,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    headers = {"X-Dashboard-Token": server.upload_token}
    try:
        with urllib.request.urlopen(f"{base_url}/api/health") as response:
            health = json.loads(response.read())
        assert health["status"] == "ok"
        assert health["sync"]["state"] == "idle"

        start_request = urllib.request.Request(
            f"{base_url}/api/sync-journal",
            data=b"",
            method="POST",
            headers=headers,
        )
        with urllib.request.urlopen(start_request) as response:
            assert response.status == 202
            assert json.loads(response.read())["state"] == "running"
        assert sync_started.wait(timeout=1)

        try:
            urllib.request.urlopen(start_request)
            raise AssertionError("overlapping sync unexpectedly started")
        except urllib.error.HTTPError as exc:
            assert exc.code == 409
            assert json.loads(exc.read())["state"] == "running"

        finish_sync.set()
        status_request = urllib.request.Request(
            f"{base_url}/api/sync-journal/status",
            headers=headers,
        )
        deadline = time.monotonic() + 2
        result = {}
        while time.monotonic() < deadline:
            with urllib.request.urlopen(status_request) as response:
                result = json.loads(response.read())
            if result["state"] != "running":
                break
            time.sleep(0.01)
        assert result["state"] == "success"
        assert result["message"] == "Journal synced and dashboard rebuilt."
        assert result["completed_at"]
    finally:
        finish_sync.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_dashboard_server_rejects_sync_without_token(tmp_path):
    dashboard = tmp_path / "dashboard.html"
    dashboard.write_text("<html></html>", encoding="utf-8")
    server = create_dashboard_server(
        dashboard,
        tmp_path / "screenshots",
        0,
        sync_dashboard=lambda: DashboardSyncResult("success", "done"),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    request = urllib.request.Request(
        f"http://127.0.0.1:{server.server_port}/api/sync-journal",
        data=b"",
        method="POST",
    )
    try:
        try:
            urllib.request.urlopen(request)
            raise AssertionError("sync unexpectedly started without a token")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_dashboard_sync_controller_reports_callback_failure():
    def fail_sync():
        raise RuntimeError("private broker detail")

    controller = DashboardSyncController(fail_sync)
    started, result = controller.start()

    assert started is True
    assert result["state"] == "running"
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        result = controller.snapshot()
        if result["state"] != "running":
            break
        time.sleep(0.01)
    assert result["state"] == "error"
    assert result["message"] == "Journal sync failed: RuntimeError. The previous dashboard is still available."
    assert "private broker detail" not in result["message"]


def test_dashboard_server_accepts_only_local_lan_and_tailnet_clients(tmp_path):
    allowed = ["127.0.0.1", "10.0.0.58", "172.16.4.2", "192.168.1.20", "100.99.188.80", "::1", "fd7a:115c:a1e0::1"]
    refused = ["82.71.1.223", "8.8.8.8", "100.128.0.1", "2001:4860:4860::8888"]
    assert all(client_address_allowed(address) for address in allowed)
    assert not any(client_address_allowed(address) for address in refused)
    assert not client_address_allowed("not-an-ip")

    server = create_dashboard_server(tmp_path / "dashboard.html", tmp_path / "shots", port=0)
    try:
        assert server.verify_request(None, ("10.0.0.58", 50000))
        assert not server.verify_request(None, ("82.71.1.223", 50000))
    finally:
        server.server_close()


def test_dashboard_server_performance_endpoint(tmp_path):
    dashboard = tmp_path / "dashboard.html"
    dashboard.write_text("<html></html>", encoding="utf-8")
    calls = []

    def performance_data(filters):
        calls.append(filters)
        if "bad" in filters["dte"]:
            raise ValueError("Unknown DTE filter 'bad'.")
        if "LOCKED" in filters["symbol"]:
            raise RuntimeError("database is locked")
        return {"filters": filters, "periods": {}}

    server = create_dashboard_server(dashboard, tmp_path / "screenshots", 0, performance_data=performance_data)
    plain = create_dashboard_server(dashboard, tmp_path / "screenshots", 0)
    threads = [threading.Thread(target=item.serve_forever, daemon=True) for item in (server, plain)]
    for thread in threads:
        thread.start()

    def get(target, query, token):
        headers = {"X-Dashboard-Token": token} if token else {}
        request = urllib.request.Request(f"http://127.0.0.1:{target.server_port}/api/performance{query}", headers=headers)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        status, body = get(server, "?strategy=put-credit-spread&strategy=iron-condor&symbol=SPY&dte=0DTE", server.upload_token)
        assert status == 200
        assert body["filters"] == {"strategy": ["put-credit-spread", "iron-condor"], "symbol": ["SPY"], "dte": ["0DTE"], "vix": []}

        status, body = get(server, "", server.upload_token)
        assert status == 200
        assert body["filters"] == {"strategy": [], "symbol": [], "dte": [], "vix": []}

        status, body = get(server, "?dte=0DTE", None)
        assert status == 403 and "error" in body
        status, body = get(server, "?dte=0DTE", "wrong-token")
        assert status == 403 and "error" in body
        assert len(calls) == 2

        status, body = get(server, "?dte=bad", server.upload_token)
        assert status == 400 and body == {"error": "Unknown DTE filter 'bad'."}

        status, body = get(server, "?symbol=LOCKED", server.upload_token)
        assert status == 500 and body == {"error": "Could not read the journal. Try again in a moment."}

        status, body = get(plain, "", plain.upload_token)
        assert status == 404
        assert body == {"error": "Performance data is not available on this dashboard."}
    finally:
        for item, thread in zip((server, plain), threads):
            item.shutdown()
            item.server_close()
            thread.join(timeout=2)


def test_dashboard_server_performance_report_endpoint(tmp_path):
    dashboard = tmp_path / "dashboard.html"
    dashboard.write_text("<html></html>", encoding="utf-8")
    calls = []

    def performance_report(filters, options):
        calls.append((filters, options))
        if "bad" in filters["dte"]:
            raise ValueError("Unknown DTE filter 'bad'.")
        if "FAIL" in filters["symbol"]:
            raise RuntimeError("boom")
        return {
            "title": "Report",
            "filename_html": "report.html",
            "filename_md": "report.md",
            "html": "<html>ok</html>",
            "markdown": "# ok\n",
            "filters": filters,
            "options": options,
        }

    server = create_dashboard_server(dashboard, tmp_path / "screenshots", 0, performance_report=performance_report)
    plain = create_dashboard_server(dashboard, tmp_path / "screenshots", 0)
    threads = [threading.Thread(target=item.serve_forever, daemon=True) for item in (server, plain)]
    for thread in threads:
        thread.start()

    def get(target, query, token):
        headers = {"X-Dashboard-Token": token} if token else {}
        request = urllib.request.Request(f"http://127.0.0.1:{target.server_port}/api/performance-report{query}", headers=headers)
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    try:
        status, body = get(server, "?period=ytd&fromYear=y2025&toYear=ytd&symbol=SPY", server.upload_token)
        assert status == 200
        assert body["html"] == "<html>ok</html>"
        assert body["filters"] == {"strategy": [], "symbol": ["SPY"], "dte": [], "vix": []}
        assert body["options"] == {"period": "ytd", "fromYear": "y2025", "toYear": "ytd"}

        status, body = get(server, "", None)
        assert status == 403 and "error" in body

        status, body = get(server, "?dte=bad", server.upload_token)
        assert status == 400 and body == {"error": "Unknown DTE filter 'bad'."}

        status, body = get(server, "?symbol=FAIL", server.upload_token)
        assert status == 500 and body == {"error": "Could not build the performance report. Try again in a moment."}

        status, body = get(plain, "", plain.upload_token)
        assert status == 404 and body == {"error": "Performance report is not available on this dashboard."}
        assert len(calls) == 3
    finally:
        for item, thread in zip((server, plain), threads):
            item.shutdown()
            item.server_close()
            thread.join(timeout=2)
