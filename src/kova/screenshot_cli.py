"""Capture real, authenticated screenshots of the running Kova web app.

The command uses a one-use browser ticket from the local Kova server and a
fresh headless Chromium context. It never exports the bearer token or reuses
the user's normal browser profile.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import typer
from rich.console import Console

from kova.client import KovaError, ensure_server
from kova.config import kova_home, load_config

console = Console()
screenshot_app = typer.Typer(
    help="Capture the live Kova interface to private PNG files.",
    invoke_without_command=True,
    no_args_is_help=False,
)


class ScreenshotError(RuntimeError):
    """A screenshot could not be captured safely or completely."""


def _capture_screenshots(
    *,
    base_url: str,
    ticket: str,
    views: tuple[str, ...],
    output_dir: Path | None,
    width: int,
    height: int,
    scale: float,
    full_page: bool,
    wait_ms: int,
) -> tuple[Path, ...]:
    """Open the authenticated local app and save one real screenshot per view."""
    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ScreenshotError(
            "Playwright is not installed. From a Kova checkout run "
            "'uv sync --group visual'; then run "
            "'uv run playwright install chromium'."
        ) from exc

    stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S-%f")
    if output_dir is None:
        directory = kova_home() / "screenshots" / stamp
    else:
        directory = output_dir.expanduser()
    if directory.exists() and directory.is_symlink():
        raise ScreenshotError("Refusing to write screenshots through a symlinked output directory.")
    if directory.exists() and not directory.is_dir():
        raise ScreenshotError(f"Screenshot output is not a directory: {directory}")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)

    origin = base_url.rstrip("/")
    login_url = f"{origin}/app#ticket={quote(ticket, safe='')}"
    paths: list[Path] = []

    try:
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(headless=True)
            except PlaywrightError as exc:
                raise ScreenshotError(
                    "Chromium could not start. Install it with "
                    "'uv run playwright install chromium' and retry."
                ) from exc
            try:
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    device_scale_factor=scale,
                )
                page = context.new_page()
                try:
                    with page.expect_response(f"{origin}/app/login", timeout=20_000) as login:
                        page.goto(login_url, wait_until="domcontentloaded", timeout=30_000)
                    if not login.value.ok:
                        raise ScreenshotError(
                            f"Kova browser login failed (HTTP {login.value.status}). "
                            "Run 'kova restart' and try again."
                        )
                    page.wait_for_function(
                        "() => Boolean(window.KovaImages?.open && window.KovaPanel?.open)",
                        timeout=15_000,
                    )
                    # Match the deterministic visual-test setup without changing
                    # the user's saved theme or motion preferences.
                    page.evaluate("() => { document.documentElement.dataset.motion = 'off'; }")
                    page.evaluate("() => document.fonts.ready.then(() => true)")

                    for view in views:
                        if view == "images":
                            # Keep the whole app visible: the sidebar, chat area,
                            # and Images workspace are all part of this capture.
                            panel_width = max(480, min(760, round(width * 0.42)))
                            page.evaluate(
                                "(value) => document.documentElement.style.setProperty('--pane-panel-w', value + 'px')",
                                panel_width,
                            )
                            page.evaluate("() => window.KovaImages.open()")
                            panel = page.locator("#side-panel")
                            panel.wait_for(state="visible", timeout=15_000)
                            page.locator(".images-workspace").wait_for(
                                state="visible", timeout=15_000
                            )
                        elif view == "marketplace":
                            # Open the same first-party marketplace control as the app.
                            # The hidden launcher exists to expose a single launch path
                            # to keyboard/palette actions and other shell surfaces.
                            page.evaluate(
                                "() => document.getElementById('open-marketplace')?.click()"
                            )
                            marketplace = page.locator('dialog[aria-label="Plugin marketplace"]')
                            marketplace.wait_for(state="visible", timeout=15_000)
                            marketplace.locator(".ext-list .panel-item").first.wait_for(
                                state="visible", timeout=15_000
                            )
                            page.wait_for_function(
                                """() => {
                                    const footer = document.querySelector(
                                        'dialog[aria-label="Plugin marketplace"] .ext-source'
                                    );
                                    return footer && footer.textContent.trim().length > 0;
                                }""",
                                timeout=15_000,
                            )
                        else:
                            page.locator("#prompt").wait_for(
                                state="visible", timeout=15_000
                            )

                        if wait_ms:
                            page.wait_for_timeout(wait_ms)

                        path = directory / f"kova-{view}-{stamp}.png"
                        page.screenshot(
                            path=str(path),
                            full_page=full_page,
                            animations="disabled",
                        )
                        if os.name != "nt":
                            path.chmod(0o600)
                        paths.append(path)
                except PlaywrightTimeoutError as exc:
                    raise ScreenshotError(
                        "Timed out waiting for Kova to finish opening the requested view. "
                        "Check that the server is healthy, then retry."
                    ) from exc
                except PlaywrightError as exc:
                    raise ScreenshotError(f"Chromium could not capture the Kova UI: {exc}") from exc
                finally:
                    context.close()
            finally:
                browser.close()
    except ScreenshotError:
        raise
    except PlaywrightError as exc:
        raise ScreenshotError(f"Chromium screenshot capture failed: {exc}") from exc

    manifest = {
        "application": "Kova",
        "captured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "views": list(views),
        "viewport": {"width": width, "height": height},
        "device_scale_factor": scale,
        "full_page": full_page,
        "files": [path.name for path in paths],
    }
    manifest_path = directory / f"kova-capture-{stamp}.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    if os.name != "nt":
        manifest_path.chmod(0o600)
    return (*paths, manifest_path)


@screenshot_app.callback()
def capture(
    view: str = typer.Option(
        "images",
        "--view",
        help="What to capture: images, marketplace, chat, or all (chat and Images separately).",
    ),
    output_dir: Path | None = typer.Option(
        None,
        "--output-dir",
        "-o",
        help="Save files here. Default: KOVA_HOME/screenshots/<timestamp>/",
    ),
    width: int = typer.Option(1440, "--width", min=320, max=3840, help="Browser viewport width in CSS pixels."),
    height: int = typer.Option(900, "--height", min=240, max=2160, help="Browser viewport height in CSS pixels."),
    scale: float = typer.Option(1.25, "--scale", min=1.0, max=2.0, help="Screenshot pixel scale (device scale factor)."),
    full_page: bool = typer.Option(False, "--full-page", help="Capture the full scrollable app view, not only the Images panel."),
    wait_ms: int = typer.Option(1500, "--wait-ms", min=0, max=30_000, help="Extra time for the UI to settle."),
) -> None:
    """Capture a live, authenticated screenshot of Kova's web interface."""
    views_by_option = {
        "images": ("images",),
        "marketplace": ("marketplace",),
        "chat": ("chat",),
        "all": ("chat", "images"),
    }
    if view not in views_by_option:
        raise typer.BadParameter("Choose --view images, marketplace, chat, or all.")

    client = None
    try:
        client = ensure_server(load_config())
        files = _capture_screenshots(
            base_url=client.base_url,
            ticket=client.app_ticket(),
            views=views_by_option[view],
            output_dir=output_dir,
            width=width,
            height=height,
            scale=scale,
            full_page=full_page,
            wait_ms=wait_ms,
        )
    except (KovaError, OSError, ScreenshotError) as exc:
        console.print(f"[red]Screenshot failed:[/red] {exc}")
        raise typer.Exit(1) from exc
    finally:
        if client is not None:
            client.http.close()

    console.print("[green]Live Kova screenshots saved:[/green]")
    for path in files:
        console.print(f"  {path}")
