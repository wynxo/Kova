"""Capture the five real browser-rendered Kova UI explorations for review."""

from __future__ import annotations

import json
import shutil
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "artifacts" / "ui-explorations"
PAGE = "design/ui-explorations/index.html"
VARIANTS = [
    ("minimal", "01-minimal.png", "1 · Minimal"),
    ("trace", "02-trace.png", "2 · Trace"),
    ("workspace", "03-workspace.png", "3 · Workspace"),
    ("compact", "04-compact.png", "4 · Compact"),
    ("bench", "05-bench-light.png", "5 · Bench light"),
]


def make_contact_sheet(paths: list[Path], destination: Path) -> None:
    """Create a labelled overview from the actual Chromium screenshots."""
    thumb_width = 760
    thumb_height = 475
    label_height = 44
    gutter = 24
    columns = 2
    rows = (len(paths) + columns - 1) // columns
    canvas = Image.new(
        "RGB",
        (gutter + columns * (thumb_width + gutter), gutter + rows * (thumb_height + label_height + gutter)),
        "#161616",
    )
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 20)
    except OSError:
        font = ImageFont.load_default()
    for index, (path, (_, _, label)) in enumerate(zip(paths, VARIANTS, strict=True)):
        image = Image.open(path).convert("RGB")
        image.thumbnail((thumb_width, thumb_height), Image.Resampling.LANCZOS)
        x = gutter + (index % columns) * (thumb_width + gutter)
        y = gutter + (index // columns) * (thumb_height + label_height + gutter)
        canvas.paste(image, (x, y + label_height))
        draw.text((x, y + 8), label, fill="#f3f3f3", font=font)
    canvas.save(destination, format="PNG", optimize=True)


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}/{PAGE}"

    screenshots: list[Path] = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 1600, "height": 1000}, device_scale_factor=1)
                for variant, filename, _label in VARIANTS:
                    response = page.goto(f"{base_url}?variant={variant}&capture=1", wait_until="networkidle")
                    if response is None or not response.ok:
                        raise RuntimeError(f"Could not load the {variant} preview page.")
                    page.evaluate("() => document.fonts.ready.then(() => true)")
                    page.wait_for_selector(".app-shell")
                    if not page.locator("body").evaluate(
                        "(element, name) => element.classList.contains('variant-' + name)", variant
                    ):
                        raise RuntimeError(f"The {variant} style was not applied.")
                    page.locator(".composer-footnote").get_by_text(
                        "Interactive prototype · no model connected"
                    ).wait_for(timeout=3000)
                    destination = OUTPUT / filename
                    page.screenshot(path=str(destination), full_page=False, animations="disabled")
                    # Re-save through Pillow to ensure the delivered PNG contains no metadata.
                    clean = Image.open(destination).convert("RGB")
                    clean.save(destination, format="PNG", optimize=True)
                    screenshots.append(destination)

                # Verify that the prototype's composer accepts and displays input.
                page.goto(f"{base_url}?variant=minimal&test=1", wait_until="networkidle")
                page.locator("#prompt").fill("Check the interactive preview")
                page.locator("#composer").evaluate("(form) => form.requestSubmit()")
                page.get_by_text("Check the interactive preview", exact=True).wait_for(timeout=3000)
                if page.locator(".message.user-message").count() < 2:
                    raise RuntimeError("The composer interaction did not append a message.")
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    contact_sheet = OUTPUT / "00-overview.png"
    make_contact_sheet(screenshots, contact_sheet)
    # Include a self-contained, locally servable copy of the actual webpage.
    # Preserve the same relative paths used by its CSS and font references.
    bundle = OUTPUT / "web-preview"
    for relative in (
        PAGE,
        "design/ui-explorations/styles.css",
        "design/ui-explorations/preview.js",
        "design/ui-explorations/tweaks.css",
        "design/ui-explorations/README.md",
    ):
        destination = bundle / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, destination)

    for relative in (
        "src/kova/web_assets/tokens.css",
        "src/kova/web_assets/fonts/Geologica-latin.woff2",
    ):
        destination = bundle / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, destination)
    manifest = {
        "page": PAGE,
        "capture": "Chromium",
        "viewport": {"width": 1600, "height": 1000},
        "variants": [{"id": key, "file": filename, "label": label} for key, filename, label in VARIANTS],
        "overview": contact_sheet.name,
        "note": "Static, interactive frontend exploration. The local model backend is not connected.",
    }
    (OUTPUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Captured {len(screenshots)} real browser screenshots in {OUTPUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()