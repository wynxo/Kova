"""Guard the app CSS against hard-coded colours, spacing and motion values."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "kova_check_style_tokens", ROOT / "scripts" / "check_style_tokens.py")
assert SPEC and SPEC.loader
style_tokens = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(style_tokens)


def test_scanner_reports_exact_file_and_line_for_colour_spacing_and_motion():
    css = (
        "/* a comment is not a declaration: color: #fff; */\n"
        ".card {\n"
        "  color: var(--fg-default);\n"
        "  padding: 8px;\n"
        "  border: 1px solid rebeccapurple;\n"
        "  animation: pulse 2s ease-in-out infinite;\n"
        "}\n"
    )
    findings = style_tokens.scan_stylesheet(css, "src/kova/web_assets/card.css")
    assert [(item["line"], item["kind"], item["property"]) for item in findings] == [
        (4, "spacing", "padding"),
        (5, "color", "border"),
        (6, "motion", "animation"),
    ]
    assert all(item["path"] == "src/kova/web_assets/card.css" for item in findings)


def test_semantic_tokens_and_zero_dimensions_are_allowed():
    css = """
    .card {
      color: var(--fg-default);
      background: var(--bg-surface);
      border-radius: var(--radius-md);
      padding: var(--space-4);
      margin: 0;
      gap: 0px;
      transition: opacity var(--motion-fast) var(--motion-ease-standard);
    }
    """
    assert style_tokens.scan_stylesheet(css, "src/kova/web_assets/card.css") == []


def test_generated_token_stylesheet_is_not_linted():
    css = ":root { --fg-default: #ffffff; --space-1: 4px; --motion-fast: 120ms; }"
    assert style_tokens.scan_stylesheet(css, "src/kova/web_assets/tokens.css") == []


def test_literal_fallbacks_inside_var_calls_are_still_checked():
    css = (
        ".card { padding: var(--space-3, 12px); "
        "color: var(--fg-default, #fff); "
        "transition: opacity var(--motion-fast, 120ms) ease; }"
    )
    findings = style_tokens.scan_stylesheet(css, "src/kova/web_assets/card.css")
    assert [(item["kind"], item["property"]) for item in findings] == [
        ("spacing", "padding"),
        ("color", "color"),
        ("motion", "transition"),
    ]


def test_adjacent_css_declarations_are_all_scanned_without_skipping_semicolons():
    css = ".card { padding: 8px; gap: 4px; margin: 2px; border-radius: 6px; }"
    findings = style_tokens.scan_stylesheet(css, "src/kova/web_assets/card.css")
    assert [item["property"] for item in findings] == [
        "padding", "gap", "margin", "border-radius",
    ]


def test_compact_component_animation_declarations_are_detected():
    cases = [
        ("src/kova/web_assets/app.css", '.plan-in_progress .plan-mark::after { content:""; width:6px; height:6px; border-radius:50%; background:var(--fg-default); animation:pulse 1.4s ease-in-out infinite; }', "pulse 1.4s ease-in-out infinite"),
        ("src/kova/web_assets/thinking.css", '[data-thinking="thunderstorm"] .thinking-bolt { display:block; animation:thinking-bolt 2.4s ease-in-out infinite; }', "thinking-bolt 2.4s ease-in-out infinite"),
        ("src/kova/web_assets/thinking.css", '[data-thinking="orbit"] .thinking-orbit { display:block; animation:thinking-orbit 2.6s linear infinite; }', "thinking-orbit 2.6s linear infinite"),
        ("src/kova/web_assets/thinking.css", '[data-thinking="charge"] .thinking-fill { display:block; animation:thinking-charge 2.8s ease-in-out infinite; }', "thinking-charge 2.8s ease-in-out infinite"),
    ]
    for path, css, expected in cases:
        findings = style_tokens.scan_stylesheet(css, path)
        assert len(findings) == 1, (path, findings)
        assert findings[0]["property"] == "animation"
        assert findings[0]["value"] == expected


def test_allowlist_is_exact_counted_and_reports_new_occurrences(tmp_path):
    css_root = tmp_path / "src" / "kova" / "web_assets"
    css_root.mkdir(parents=True)
    (css_root / "legacy.css").write_text(
        ".one { margin-left: -1px; }\n.two { margin-left: -1px; }\n",
        encoding="utf-8",
    )
    exceptions = [{
        "path": "src/kova/web_assets/legacy.css",
        "property": "margin-left",
        "value": "-1px",
        "count": 1,
        "reason": "The one-pixel overlap keeps the decorative mark optically centered.",
    }]
    errors = style_tokens.audit(tmp_path, exceptions)
    assert len(errors) == 1
    assert errors[0].startswith("src/kova/web_assets/legacy.css:2:")
    assert "margin-left: -1px" in errors[0]


def test_stale_allowlist_entries_fail(tmp_path):
    css_root = tmp_path / "src" / "kova" / "web_assets"
    css_root.mkdir(parents=True)
    (css_root / "legacy.css").write_text(".one { margin: 0; }\n", encoding="utf-8")
    exceptions = [{
        "path": "src/kova/web_assets/legacy.css",
        "property": "margin-left",
        "value": "-1px",
        "count": 1,
        "reason": "A temporary visual alignment exception that should be removed when fixed.",
    }]
    errors = style_tokens.audit(tmp_path, exceptions)
    assert len(errors) == 1 and "stale exception" in errors[0]


def test_exception_file_requires_reason_and_safe_app_css_path(tmp_path):
    path = tmp_path / "exceptions.json"
    path.write_text(json.dumps({"schema": 1, "exceptions": [{
        "path": "../outside.css",
        "property": "color",
        "value": "#fff",
        "count": 1,
        "reason": "A reason long enough to satisfy validation.",
    }]}), encoding="utf-8")
    try:
        style_tokens.load_exceptions(path)
    except ValueError as exc:
        assert "app stylesheet" in str(exc)
    else:
        raise AssertionError("an exception outside app CSS was accepted")


def test_a_non_generated_raw_colour_is_caught_in_custom_properties():
    findings = style_tokens.scan_stylesheet(
        ":root { --panel-custom: #121212; }",
        "src/kova/web_assets/custom.css",
    )
    assert [(item["kind"], item["property"]) for item in findings] == [("color", "--panel-custom")]


def test_repository_stylesheets_pass_with_the_exact_exception_registry():
    exceptions = style_tokens.load_exceptions()
    assert exceptions, "exceptions must remain explicit and reasoned, not a blanket disable"
    assert style_tokens.audit(ROOT, exceptions) == []
