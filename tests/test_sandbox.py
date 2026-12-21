"""OS confinement for commands: Landlock detection, help, policy and behaviour (#42)."""

from __future__ import annotations

import os
import shlex
import sys
import uuid
from pathlib import Path

import pytest

from kova import sandbox
from kova.permissions import needs_approval
from kova.tools import core
from kova.tools.commands import run_command


def test_abi_and_availability_agree():
    abi_available = sandbox.abi_version() > 0
    strict_available = abi_available and sandbox.platform.machine().lower() in sandbox._NETWORK_SYSCALLS
    assert sandbox.available() is abi_available
    assert sandbox.available(strict=True) is strict_available


def test_strict_sandbox_rejects_home_and_ancestor_roots(monkeypatch):
    monkeypatch.setattr(sandbox, "abi_version", lambda: 3)
    monkeypatch.setattr(sandbox.platform, "machine", lambda: "x86_64")
    home = Path.home().resolve()
    assert not sandbox.available(strict=True, root=home)
    assert not sandbox.available(strict=True, root=home.parent)
    assert sandbox.available(strict=True, root=home / "projects" / "demo")


def test_env_can_disable_the_sandbox(monkeypatch):
    monkeypatch.setattr(sandbox, "_abi", None)
    monkeypatch.setenv("KOVA_SANDBOX", "off")
    try:
        assert sandbox.abi_version() == 0
        assert sandbox.available() is False
        assert sandbox.wrap(["bash", "-c", "true"], Path("/tmp")) is None
    finally:
        monkeypatch.setattr(sandbox, "_abi", None)


def test_wrap_points_at_this_interpreter(monkeypatch):
    monkeypatch.setattr(sandbox, "available", lambda **kwargs: True)
    wrapped = sandbox.wrap(["bash", "-c", "true"], Path("/tmp"))
    assert wrapped[:2] == [sandbox.sys.executable, "-m"]
    assert wrapped[-3:] == ["bash", "-c", "true"]
    strict = sandbox.wrap(["bash", "-c", "true"], Path("/tmp"), strict=True)
    assert "--strict" in strict


def test_writable_roots_include_the_working_folder(tmp_path):
    roots = sandbox.writable_roots(tmp_path)
    assert tmp_path.resolve() in roots


async def test_sandbox_confines_writes_to_the_working_folder(tmp_path):
    if not sandbox.available():
        pytest.skip("Landlock is not available on this kernel")
    work = tmp_path / "work"
    work.mkdir()
    private = Path.home() / f".kova-sandbox-probe-{uuid.uuid4().hex}"
    try:
        blocked = await run_command(f"echo nope > {private}", work, sandboxed=True)
        assert not blocked["ok"] and blocked["sandboxed"] is True
        assert not private.exists()

        allowed = await run_command("echo yes > inside.txt && cat inside.txt", work, sandboxed=True)
        assert allowed["ok"] and "yes" in allowed["output"]
        assert (work / "inside.txt").read_text().strip() == "yes"

        devnull = await run_command("echo quiet >/dev/null", work, sandboxed=True)
        assert devnull["ok"]
    finally:
        private.unlink(missing_ok=True)


async def test_sandbox_cannot_read_outside_the_working_folder(tmp_path):
    if not sandbox.available(strict=True):
        pytest.skip("Required strict Linux confinement is not available")
    work = tmp_path / "work"
    work.mkdir()
    private = Path.home() / f".kova-sandbox-read-{uuid.uuid4().hex}"
    private.write_text("private-kova-secret")
    try:
        result = await run_command(f"cat {private}", work, sandboxed=True, strict_sandbox=True)
        assert not result["ok"]
        assert "private-kova-secret" not in result["output"]
    finally:
        private.unlink(missing_ok=True)


async def test_sandbox_blocks_tcp_and_udp_sockets(tmp_path):
    if not sandbox.available(strict=True):
        pytest.skip("Required strict Linux confinement is not available")
    import socket

    work = tmp_path / "work"
    work.mkdir()
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    try:
        tcp = await run_command(
            f"{shlex.quote(sys.executable)} -c \"import socket; socket.create_connection(('127.0.0.1', {port}), timeout=1)\"",
            work, sandboxed=True, strict_sandbox=True,
        )
        udp = await run_command(
            f"{shlex.quote(sys.executable)} -c \"import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.sendto(b'x', ('127.0.0.1', 9))\"",
            work, sandboxed=True, strict_sandbox=True,
        )
        assert not tcp["ok"]
        assert not udp["ok"]
    finally:
        listener.close()


async def test_unavailable_sandbox_refuses_to_run(tmp_path, monkeypatch):
    marker = tmp_path / "should-not-exist"
    monkeypatch.setattr(sandbox, "available", lambda **kwargs: False)
    result = await run_command(f"touch {marker}", tmp_path, sandboxed=True)
    assert result["ok"] is False and result["sandboxed"] is False
    assert "sandbox" in result["error"].lower()
    assert not marker.exists()


@pytest.mark.parametrize("permission", ["manual", "auto"])
def test_a_confined_safe_command_skips_approval(permission, tmp_path):
    files = tmp_path / "files"
    assert needs_approval("run_command", {"command": "echo hi"}, permission,
                          tmp_path, files, sandboxed=True) is False


def test_a_confined_destructive_command_still_asks(tmp_path):
    # Containment stops system damage, not deleting the folder the user is in.
    assert needs_approval("run_command", {"command": "rm -rf ."}, "auto",
                          tmp_path, tmp_path / "files", sandboxed=True) is True


def test_data_loss_in_the_working_folder_still_asks_when_confined(tmp_path):
    assert needs_approval("run_command", {"command": "git reset --hard"}, "manual",
                          tmp_path, tmp_path / "files", sandboxed=True) is True


@pytest.mark.parametrize("permission", ["manual", "auto"])
def test_an_unavailable_sandbox_falls_back_to_asking(permission, tmp_path):
    files = tmp_path / "files"
    assert needs_approval("run_command", {"command": "echo hi"}, permission,
                          tmp_path, files, sandboxed=False) is True


def test_full_access_runs_unconfined_without_asking(tmp_path):
    assert needs_approval("run_command", {"command": "echo hi"}, "full",
                          tmp_path, tmp_path / "files", sandboxed=False) is False


def test_the_legacy_heuristic_is_unchanged(tmp_path):
    files = tmp_path / "files"
    assert needs_approval("run_command", {"command": "echo hi"}, "manual",
                          tmp_path, files) is True
    assert needs_approval("run_command", {"command": "echo hi"}, "auto",
                          tmp_path, files) is False
    assert needs_approval("run_command", {"command": "rm x"}, "auto",
                          tmp_path, files) is True


async def test_real_exit_125_is_not_setup_failure(tmp_path):
    if not sandbox.available():
        pytest.skip("Landlock unavailable")
    result = await run_command("echo ran; exit 125", tmp_path, sandboxed=True)
    assert result["exit_code"] == 125
    assert result["output"].strip() == "ran"
    assert result["error"] == "Command exited with status 125"


@pytest.mark.skipif(os.name == "nt", reason="Landlock launcher is Linux-only; Windows never reports the sandbox available")
async def test_launcher_setup_failure_does_not_run_command(tmp_path, monkeypatch):
    # Parent sees availability, but the launcher genuinely cannot apply Landlock.
    monkeypatch.setattr(sandbox, "available", lambda *, strict=False, root=None: True)
    monkeypatch.setenv("KOVA_SANDBOX", "off")
    marker = tmp_path / "must-not-exist"
    result = await run_command(f"touch {marker}", tmp_path, sandboxed=True)
    assert result["exit_code"] == 125
    assert "could not be established" in result["error"]
    assert not marker.exists()


async def test_explicit_approval_keeps_the_legacy_sandbox(monkeypatch, tmp_path):
    calls = []

    async def fake_run_command(command, cwd, timeout=60, sandboxed=False, strict_sandbox=False, on_output=None):
        calls.append((sandboxed, strict_sandbox))
        return {"ok": True}

    monkeypatch.setattr(core, "run_command", fake_run_command)
    tool = next(item for item in core.tools(tmp_path, sandboxed=True, strict_sandbox=True)
                if item.name == "run_command")
    await tool.run({"command": "echo automatic"})
    await tool.run({"command": "echo approved", "_approved": True})
    assert calls == [(True, True), (True, False)]
