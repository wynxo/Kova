#!/usr/bin/env python3
"""Render and smoke-test the five Kova product redesign explorations."""
from __future__ import annotations
import json
import shutil
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from io import BytesIO
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts" / "kova-redesigns"
CONCEPTS = [
    ("deck", "01-command-deck", "Command Deck"),
    ("studio", "02-canvas-workspace", "Canvas Workspace"),
    ("mission", "03-mission-control", "Mission Control"),
    ("focus", "04-focus-reader", "Focus Reader"),
    ("flow", "05-agent-flow-studio", "Agent Flow Studio"),
]

def start_server():
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    server._thread = thread
    return server

def check_interactions(page, concept):
    if concept == "deck":
        page.get_by_role("button", name="Prepare patch preview").click()
        assert page.locator(".demo-toast").inner_text() == "A reviewable patch preview was prepared"
    elif concept == "studio":
        page.get_by_role("button", name="Manifest").click()
        assert "local-image-engine" in page.locator("#canvas-view").inner_text()
    elif concept == "mission":
        page.get_by_role("button", name="Needs me").click()
        visible = page.locator(".mission-card:visible").count()
        assert visible == 1, f"Expected one approval item, saw {visible}"
        page.locator('[data-mission="security"]').click()
        assert page.locator("#mission-title").inner_text() == "Review file-system access"
    elif concept == "focus":
        disclosure = page.locator("[data-expand='trace']")
        assert disclosure.get_attribute("aria-expanded") == "true"
        disclosure.click()
        assert disclosure.get_attribute("aria-expanded") == "false"
        disclosure.click()
        assert disclosure.get_attribute("aria-expanded") == "true"
    elif concept == "flow":
        page.locator('.graph-node[data-node="3"]').click()
        assert page.locator("#node-title").inner_text() == "Trace shared state"
        assert "STEP 03" in page.locator("#node-kind").inner_text()

def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    server = start_server()
    base = f"http://127.0.0.1:{server.server_port}/design/redesigns/index.html"
    manifest = []
    errors = []
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                for concept, filename, title in CONCEPTS:
                    context = browser.new_context(
                        viewport={"width": 1600, "height": 1050},
                        device_scale_factor=1, locale="en-US", timezone_id="UTC",
                        color_scheme="dark", reduced_motion="reduce",
                    )
                    page = context.new_page()
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    response = page.goto(f"{base}?concept={concept}", wait_until="networkidle")
                    assert response and response.ok, f"{title} did not load"
                    page.wait_for_function("window.__kovaRedesignReady === true")
                    page.evaluate("() => document.fonts.ready")
                    page.wait_for_timeout(120)
                    visible = page.locator(".concept:visible").count()
                    assert visible == 1, f"{title}: expected one visible concept, got {visible}"
                    screenshot = page.screenshot(full_page=False, animations="disabled", caret="hide")
                    path = OUT / f"{filename}.png"
                    with Image.open(BytesIO(screenshot)) as image:
                        clean = image.convert("RGB")
                        clean.save(path, format="PNG", optimize=True)
                    assert clean.width == 1600, f"{title}: unexpected screenshot width"
                    check_interactions(page, concept)
                    manifest.append({
                        "concept": concept, "title": title, "file": path.name,
                        "width": clean.width, "height": clean.height,
                        "interaction_smoke_test": "passed",
                    })
                    context.close()
                assert not errors, "Browser errors: " + "; ".join(errors)
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        server._thread.join(timeout=5)

    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    thumbs = []
    for item in manifest:
        with Image.open(OUT / item["file"]) as source:
            thumb = source.convert("RGB")
            thumb.thumbnail((760, 500))
            thumbs.append((item["title"], thumb.copy()))
    sheet = Image.new("RGB", (1560, 3 * 540), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    for index, (title, thumb) in enumerate(thumbs):
        x = 14 + (index % 2) * 780
        y = 12 + (index // 2) * 540
        draw.text((x + 4, y), title, fill=(230, 230, 230))
        sheet.paste(thumb, (x, y + 28))
    sheet.save(OUT / "overview.png", optimize=True)
    print(f"Captured {len(manifest)} redesigns; all interaction checks passed.")
    for item in manifest:
        print(f"- {item['title']}: {item['file']} ({item['width']} x {item['height']})")

if __name__ == "__main__":
    main()
