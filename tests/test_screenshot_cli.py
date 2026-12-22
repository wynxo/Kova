"""CLI coverage for authenticated live screenshot capture."""

from types import SimpleNamespace

from typer.testing import CliRunner

import kova.cli as cli
import kova.screenshot_cli as screenshots


def test_screenshot_uses_a_one_use_ticket_and_closes_the_client(tmp_path, monkeypatch):
    calls = {}
    client = SimpleNamespace(
        base_url="http://127.0.0.1:7700",
        app_ticket=lambda: "single-use-ticket",
        http=SimpleNamespace(close=lambda: calls.setdefault("closed", True)),
    )

    monkeypatch.setattr(screenshots, "load_config", lambda: "config")
    monkeypatch.setattr(screenshots, "ensure_server", lambda config: client)

    def fake_capture(**kwargs):
        calls.update(kwargs)
        return (tmp_path / "kova-chat.png", tmp_path / "kova-images.png")

    monkeypatch.setattr(screenshots, "_capture_screenshots", fake_capture)
    result = CliRunner().invoke(
        cli.app,
        ["screenshot", "--view", "all", "--output-dir", str(tmp_path), "--width", "1600"],
    )

    assert result.exit_code == 0, result.output
    assert calls["base_url"] == "http://127.0.0.1:7700"
    assert calls["ticket"] == "single-use-ticket"
    assert calls["views"] == ("chat", "images")
    assert calls["output_dir"] == tmp_path
    assert calls["width"] == 1600
    assert calls["height"] == 900
    assert calls["scale"] == 1.25
    assert calls["closed"] is True
    assert "Live Kova screenshots saved" in result.output


def test_screenshot_can_capture_marketplace(monkeypatch):
    calls = {}
    client = SimpleNamespace(
        base_url="http://127.0.0.1:7700",
        app_ticket=lambda: "single-use-ticket",
        http=SimpleNamespace(close=lambda: calls.setdefault("closed", True)),
    )
    monkeypatch.setattr(screenshots, "load_config", lambda: "config")
    monkeypatch.setattr(screenshots, "ensure_server", lambda config: client)
    monkeypatch.setattr(
        screenshots,
        "_capture_screenshots",
        lambda **kwargs: (calls.update(kwargs) or ()),
    )

    result = CliRunner().invoke(cli.app, ["screenshot", "--view", "marketplace"])

    assert result.exit_code == 0, result.output
    assert calls["views"] == ("marketplace",)
    assert calls["closed"] is True


def test_screenshot_rejects_unknown_views_before_starting_server(monkeypatch):
    monkeypatch.setattr(
        screenshots,
        "ensure_server",
        lambda _config: (_ for _ in ()).throw(AssertionError("server should not start")),
    )
    result = CliRunner().invoke(cli.app, ["screenshot", "--view", "pretend"])

    assert result.exit_code == 2
    assert "Choose --view images, marketplace, chat, or all" in result.output
