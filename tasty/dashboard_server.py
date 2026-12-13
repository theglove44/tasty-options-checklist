from __future__ import annotations

import ipaddress
import json
import logging
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Literal
from urllib.parse import parse_qs, unquote, urlparse


LOGGER = logging.getLogger(__name__)
DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER = "__INDEX_0DTE_UPLOAD_TOKEN__"
MAX_SCREENSHOT_BYTES = 15 * 1024 * 1024
MAX_NOTE_BYTES = 16 * 1024
PERFORMANCE_FILTER_GROUPS = ("strategy", "symbol", "dte", "vix")
SCREENSHOT_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
WORKSPACE_ASSET_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".html": "text/html; charset=utf-8",
}
IMAGE_NAME_PATTERN = re.compile(r"^[0-9a-f]{16}\.(?:png|jpg|jpeg|webp|gif)$")
META_REFRESH_PATTERN = re.compile(r"\s*<meta\b[^>]*http-equiv=[\"']refresh[\"'][^>]*>", re.IGNORECASE)


@dataclass(frozen=True)
class DashboardSyncResult:
    status: Literal["success", "warning", "error"]
    message: str


class DashboardSyncController:
    def __init__(self, callback: Callable[[], DashboardSyncResult] | None) -> None:
        self.callback = callback
        self.lock = threading.Lock()
        self.state = "idle"
        self.message = "Ready to sync."
        self.started_at: str | None = None
        self.completed_at: str | None = None

    def snapshot(self) -> dict[str, object]:
        with self.lock:
            return {
                "available": self.callback is not None,
                "state": self.state,
                "message": self.message,
                "started_at": self.started_at,
                "completed_at": self.completed_at,
            }

    def start(self) -> tuple[bool, dict[str, object]]:
        with self.lock:
            if self.callback is None:
                return False, {
                    "available": False,
                    "state": "unavailable",
                    "message": "Journal sync is not enabled for this dashboard server.",
                    "started_at": None,
                    "completed_at": None,
                }
            if self.state == "running":
                return False, {
                    "available": True,
                    "state": self.state,
                    "message": self.message,
                    "started_at": self.started_at,
                    "completed_at": self.completed_at,
                }
            self.state = "running"
            self.message = "Syncing journal and rebuilding dashboard…"
            self.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.completed_at = None
            snapshot = {
                "available": True,
                "state": self.state,
                "message": self.message,
                "started_at": self.started_at,
                "completed_at": self.completed_at,
            }
        threading.Thread(target=self._run, name="dashboard-journal-sync", daemon=True).start()
        return True, snapshot

    def _run(self) -> None:
        try:
            assert self.callback is not None
            result = self.callback()
        except Exception as exc:
            result = DashboardSyncResult(
                "error",
                f"Journal sync failed: {type(exc).__name__}. The previous dashboard is still available.",
            )
        with self.lock:
            self.state = result.status
            self.message = result.message
            self.completed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")


def screenshot_extension(payload: bytes) -> str | None:
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if payload.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if payload.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(payload) >= 12 and payload.startswith(b"RIFF") and payload[8:12] == b"WEBP":
        return ".webp"
    return None


# Tailscale hands out addresses from these ranges; plain is_private does not cover them.
TAILNET_NETWORKS = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)


def client_address_allowed(address: str) -> bool:
    """Allow this machine, the home LAN, and Tailscale devices; refuse everything else."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or any(ip in network for network in TAILNET_NETWORKS)


class DashboardServer(ThreadingHTTPServer):
    dashboard_path: Path
    screenshot_dir: Path
    upload_token: str
    render_month: Callable[[str], str] | None
    performance_data: Callable[[dict[str, list[str]]], dict] | None
    performance_report: Callable[[dict[str, list[str]], dict[str, str]], dict] | None
    sync_controller: DashboardSyncController
    other_trades_data: Callable[[str, str | None], dict | None] | None
    workspace_dir: Path | None

    def verify_request(self, request: object, client_address: tuple[str, int]) -> bool:
        # Dropped before any response, so refused clients learn nothing about the dashboard.
        return client_address_allowed(client_address[0])


class DashboardRequestHandler(BaseHTTPRequestHandler):
    server: DashboardServer

    def send_bytes(self, payload: bytes, content_type: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, payload: dict[str, object], status: HTTPStatus = HTTPStatus.OK) -> None:
        self.send_bytes(json.dumps(payload).encode("utf-8"), "application/json; charset=utf-8", status)

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path.startswith("/api/other/"):
            self.send_other_trades(path)
            return
        if path in {"/workspace", "/workspace/"} or (path == "/" and self.server.workspace_dir is not None):
            self.send_workspace_index()
            return
        if path.startswith("/workspace/assets/"):
            self.send_workspace_asset(path.removeprefix("/workspace/assets/"))
            return
        if path == "/api/health":
            self.send_json({"status": "ok", "sync": self.server.sync_controller.snapshot()})
            return
        if path == "/api/sync-journal/status":
            if not secrets.compare_digest(self.headers.get("X-Dashboard-Token", ""), self.server.upload_token):
                self.send_json({"error": "Invalid dashboard action token."}, HTTPStatus.FORBIDDEN)
                return
            self.send_json(self.server.sync_controller.snapshot())
            return
        if path == "/api/performance":
            if not secrets.compare_digest(self.headers.get("X-Dashboard-Token", ""), self.server.upload_token):
                self.send_json({"error": "Invalid dashboard action token."}, HTTPStatus.FORBIDDEN)
                return
            if self.server.performance_data is None:
                self.send_json({"error": "Performance data is not available on this dashboard."}, HTTPStatus.NOT_FOUND)
                return
            query = parse_qs(parsed_url.query)
            filters = {group: query.get(group, []) for group in PERFORMANCE_FILTER_GROUPS}
            try:
                payload = self.server.performance_data(filters)
            except ValueError as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            except Exception:  # e.g. a locked journal; the page keeps its current numbers
                LOGGER.exception("Performance data request failed")
                self.send_json({"error": "Could not read the journal. Try again in a moment."}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            self.send_json(payload)
            return
        if path == "/api/performance-report":
            if not secrets.compare_digest(self.headers.get("X-Dashboard-Token", ""), self.server.upload_token):
                self.send_json({"error": "Invalid dashboard action token."}, HTTPStatus.FORBIDDEN)
                return
            if self.server.performance_report is None:
                self.send_json({"error": "Performance report is not available on this dashboard."}, HTTPStatus.NOT_FOUND)
                return
            query = parse_qs(parsed_url.query)
            filters = {group: query.get(group, []) for group in PERFORMANCE_FILTER_GROUPS}
            options = {
                key: query.get(key, [""])[0]
                for key in ("period", "fromYear", "toYear")
                if query.get(key, [""])[0]
            }
            try:
                payload = self.server.performance_report(filters, options)
            except ValueError as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            except Exception:
                LOGGER.exception("Performance report request failed")
                self.send_json({"error": "Could not build the performance report. Try again in a moment."}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            self.send_json(payload)
            return
        if path in {"/", f"/{self.server.dashboard_path.name}"}:
            try:
                requested_month = parse_qs(parsed_url.query).get("month", [None])[0]
                if requested_month and self.server.render_month:
                    content = self.server.render_month(requested_month)
                else:
                    content = self.server.dashboard_path.read_text(encoding="utf-8")
            except ValueError as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            except OSError:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            content = META_REFRESH_PATTERN.sub("", content)
            content = content.replace(DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER, self.server.upload_token)
            self.send_bytes(content.encode("utf-8"), "text/html; charset=utf-8")
            return
        screenshot_match = re.fullmatch(r"/api/trades/([0-9a-f]{16})/screenshot", path)
        if screenshot_match:
            if not secrets.compare_digest(self.headers.get("X-Dashboard-Token", ""), self.server.upload_token):
                self.send_json({"error": "Invalid dashboard upload token."}, HTTPStatus.FORBIDDEN)
                return
            card_id = screenshot_match.group(1)
            screenshot = next(
                (
                    self.server.screenshot_dir / f"{card_id}{extension}"
                    for extension in SCREENSHOT_EXTENSIONS
                    if (self.server.screenshot_dir / f"{card_id}{extension}").is_file()
                ),
                None,
            )
            url = f"/trade-images/{screenshot.name}?v={screenshot.stat().st_mtime_ns}" if screenshot else None
            self.send_json({"url": url})
            return
        note_match = re.fullmatch(r"/api/trades/([0-9a-f]{16})/note", path)
        if note_match:
            if not secrets.compare_digest(self.headers.get("X-Dashboard-Token", ""), self.server.upload_token):
                self.send_json({"error": "Invalid dashboard upload token."}, HTTPStatus.FORBIDDEN)
                return
            note_path = self.server.screenshot_dir / f"{note_match.group(1)}.txt"
            try:
                note = note_path.read_text(encoding="utf-8") if note_path.is_file() else ""
            except (OSError, UnicodeError):
                self.send_json({"error": "Trade note could not be read."}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            self.send_json({"note": note})
            return
        match = re.fullmatch(r"/(?:[^/]+/)*([^/]+)", path)
        if match and IMAGE_NAME_PATTERN.fullmatch(match.group(1)):
            image_path = self.server.screenshot_dir / match.group(1)
            if not image_path.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            content_type = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".webp": "image/webp",
                ".gif": "image/gif",
            }[image_path.suffix.lower()]
            self.send_bytes(image_path.read_bytes(), content_type)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def send_workspace_index(self) -> None:
        if self.server.workspace_dir is None:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        index_path = self.server.workspace_dir / "index.html"
        try:
            content = index_path.read_text(encoding="utf-8")
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        content = content.replace(DASHBOARD_UPLOAD_TOKEN_PLACEHOLDER, self.server.upload_token)
        self.send_bytes(content.encode("utf-8"), "text/html; charset=utf-8")

    def send_workspace_asset(self, rel_path: str) -> None:
        if self.server.workspace_dir is None or not rel_path or rel_path.startswith("/"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        decoded = unquote(rel_path)
        parts = Path(decoded).parts
        if not parts or any(part in {"", ".", ".."} or part.startswith(".") for part in parts):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        root = self.server.workspace_dir.resolve()
        candidate = (root / decoded).resolve()
        content_type = WORKSPACE_ASSET_TYPES.get(candidate.suffix.lower())
        if content_type is None or not candidate.is_relative_to(root) or not candidate.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            payload = candidate.read_bytes()
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_bytes(payload, content_type)

    def send_other_trades(self, path: str) -> None:
        supplied_token = self.headers.get("X-Dashboard-Token", "").encode("utf-8")
        if not secrets.compare_digest(supplied_token, self.server.upload_token.encode("ascii")):
            self.send_json({"error": "Invalid dashboard action token."}, HTTPStatus.FORBIDDEN)
            return

        detail = re.fullmatch(r"/api/other/trades/([^/]+)", path)
        resource = "trade" if detail else path.removeprefix("/api/other/")
        if self.server.other_trades_data is None or (not detail and resource not in {"facts", "account"}):
            self.send_json({"error": "Endpoint not found."}, HTTPStatus.NOT_FOUND)
            return
        try:
            payload = self.server.other_trades_data(resource, unquote(detail.group(1)) if detail else None)
        except Exception:
            LOGGER.error("Other trades data request failed")
            self.send_json({"error": "Could not read the journal."}, HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if payload is None:
            self.send_json({"error": "Trade not found."}, HTTPStatus.NOT_FOUND)
            return
        self.send_json(payload)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/sync-journal":
            if not secrets.compare_digest(self.headers.get("X-Dashboard-Token", ""), self.server.upload_token):
                self.send_json({"error": "Invalid dashboard action token."}, HTTPStatus.FORBIDDEN)
                return
            started, snapshot = self.server.sync_controller.start()
            if started:
                self.send_json(snapshot, HTTPStatus.ACCEPTED)
            elif snapshot["state"] == "running":
                self.send_json(snapshot, HTTPStatus.CONFLICT)
            else:
                self.send_json(snapshot, HTTPStatus.NOT_FOUND)
            return
        note_match = re.fullmatch(r"/api/trades/([0-9a-f]{16})/note", path)
        if note_match:
            self.save_note(note_match.group(1))
            return
        match = re.fullmatch(r"/api/trades/([0-9a-f]{16})/screenshot", path)
        if not match:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        supplied_token = self.headers.get("X-Dashboard-Token", "")
        if not secrets.compare_digest(supplied_token, self.server.upload_token):
            self.send_json({"error": "Invalid dashboard upload token."}, HTTPStatus.FORBIDDEN)
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            content_length = 0
        if content_length <= 0 or content_length > MAX_SCREENSHOT_BYTES:
            self.send_json({"error": "Screenshot must be between 1 byte and 15 MB."}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        payload = self.rfile.read(content_length)
        extension = screenshot_extension(payload)
        if extension is None:
            self.send_json({"error": "Use a PNG, JPEG, WebP, or GIF image."}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
            return
        card_id = match.group(1)
        self.server.screenshot_dir.mkdir(parents=True, exist_ok=True)
        for old_extension in SCREENSHOT_EXTENSIONS:
            old_path = self.server.screenshot_dir / f"{card_id}{old_extension}"
            if old_path.exists():
                old_path.unlink()
        destination = self.server.screenshot_dir / f"{card_id}{extension}"
        destination.write_bytes(payload)
        self.send_json({"url": f"/trade-images/{destination.name}?v={destination.stat().st_mtime_ns}"})

    def save_note(self, card_id: str) -> None:
        if not secrets.compare_digest(self.headers.get("X-Dashboard-Token", ""), self.server.upload_token):
            self.send_json({"error": "Invalid dashboard upload token."}, HTTPStatus.FORBIDDEN)
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            content_length = 0
        if content_length < 0 or content_length > MAX_NOTE_BYTES:
            self.send_json({"error": "Trade note is too large."}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        try:
            payload = json.loads(self.rfile.read(content_length))
            note = payload.get("note") if isinstance(payload, dict) else None
            if not isinstance(note, str):
                raise ValueError
            if len(note.encode("utf-8")) > MAX_NOTE_BYTES:
                raise OverflowError
        except (UnicodeError, json.JSONDecodeError, ValueError):
            self.send_json({"error": "Trade note must be JSON containing text."}, HTTPStatus.BAD_REQUEST)
            return
        except OverflowError:
            self.send_json({"error": "Trade note is too large."}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        self.server.screenshot_dir.mkdir(parents=True, exist_ok=True)
        note_path = self.server.screenshot_dir / f"{card_id}.txt"
        if note:
            note_path.write_text(note, encoding="utf-8")
        elif note_path.exists():
            note_path.unlink()
        self.send_json({"note": note})

    def log_message(self, format: str, *args: object) -> None:
        return


def create_dashboard_server(
    dashboard_path: Path,
    screenshot_dir: Path,
    port: int = 8765,
    render_month: Callable[[str], str] | None = None,
    host: str = "127.0.0.1",
    sync_dashboard: Callable[[], DashboardSyncResult] | None = None,
    performance_data: Callable[[dict[str, list[str]]], dict] | None = None,
    performance_report: Callable[[dict[str, list[str]], dict[str, str]], dict] | None = None,
    other_trades_data: Callable[[str, str | None], dict | None] | None = None,
    workspace_dir: Path | None = None,
) -> DashboardServer:
    server = DashboardServer((host, port), DashboardRequestHandler)
    server.dashboard_path = dashboard_path.resolve()
    server.screenshot_dir = screenshot_dir.resolve()
    server.upload_token = secrets.token_urlsafe(32)
    server.render_month = render_month
    server.performance_data = performance_data
    server.performance_report = performance_report
    server.other_trades_data = other_trades_data
    server.workspace_dir = workspace_dir.resolve() if workspace_dir is not None else None
    server.sync_controller = DashboardSyncController(sync_dashboard)
    return server


def serve_dashboard(
    dashboard_path: Path,
    screenshot_dir: Path,
    port: int = 8765,
    host: str = "127.0.0.1",
) -> None:
    server = create_dashboard_server(dashboard_path, screenshot_dir, port, host=host)
    try:
        server.serve_forever()
    finally:
        server.server_close()
