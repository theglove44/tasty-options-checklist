from __future__ import annotations

import os
import subprocess
from pathlib import Path
import plistlib
import socket
import sys

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INSTALLER = PROJECT_ROOT / "scripts" / "install_dashboard_service.sh"


def test_dashboard_service_plists_have_unique_labels_ports_and_lifecycle_settings():
    index = plistlib.loads((PROJECT_ROOT / "config/local.tasty-options-checklist.dashboard.plist").read_bytes())
    other = plistlib.loads((PROJECT_ROOT / "config/local.tasty-options-checklist.other-dashboard.plist").read_bytes())

    assert index["Label"] == "local.tasty-options-checklist.dashboard"
    assert other["Label"] == "local.tasty-options-checklist.other-dashboard"
    assert index["Label"] != other["Label"]
    assert index["ProgramArguments"][-2:] == ["--port", "__DASHBOARD_PORT__"]
    assert other["ProgramArguments"][-2:] == ["--port", "__OTHER_DASHBOARD_PORT__"]
    assert other["ProgramArguments"][2:5] == ["other-dashboard", "--no-open", "--no-initial-sync"]
    for plist in (index, other):
        assert plist["WorkingDirectory"] == "__PROJECT_DIR__"
        assert plist["RunAtLoad"] is True
        assert plist["KeepAlive"] is True
        assert plist["ThrottleInterval"] == 10
    assert index["StandardOutPath"] != other["StandardOutPath"]
    assert index["StandardErrorPath"] != other["StandardErrorPath"]


def free_local_ports(count: int) -> list[str]:
    # Ask the OS for unused ports so the preflight check never trips on
    # whatever else happens to be running on this machine.
    sockets = [socket.socket() for _ in range(count)]
    try:
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [str(sock.getsockname()[1]) for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


@pytest.mark.skipif(sys.platform != "darwin", reason="installer targets macOS launchd and needs plutil")
def test_dashboard_service_installer_dry_run_is_non_mutating_and_validates_ports(tmp_path):
    home = tmp_path / "home"
    env = {**os.environ, "HOME": str(home)}
    port, other_port = free_local_ports(2)
    result = subprocess.run(
        [str(INSTALLER), "--dry-run", "--host", "127.0.0.1", "--port", port, "--other-port", other_port],
        cwd=PROJECT_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "both plists rendered and passed plutil lint" in result.stdout
    assert not home.exists()

    equal = subprocess.run(
        [str(INSTALLER), "--dry-run", "--port", port, "--other-port", port],
        cwd=PROJECT_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    invalid = subprocess.run(
        [str(INSTALLER), "--dry-run", "--port", "0", "--other-port", other_port],
        cwd=PROJECT_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert equal.returncode == 2
    assert invalid.returncode == 2
    assert not home.exists()
