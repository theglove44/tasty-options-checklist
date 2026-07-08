from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request

from tasty.dashboard_server import DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER, create_dashboard_server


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
