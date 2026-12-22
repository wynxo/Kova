#!/usr/bin/env python3
"""Reject un-tokenized colours, spacing and motion in Kova's web stylesheets.

Generated tokens.css is the only stylesheet allowed to contain the literal
palette and scale definitions. Intentional component exceptions are kept in
design/style-token-exceptions.json with an exact file/property/value/count and
a reason; a new occurrence still fails the check.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
EXCEPTIONS_PATH = ROOT / "design" / "style-token-exceptions.json"
GENERATED = "src/kova/web_assets/tokens.css"

DECLARATION = re.compile(
    r"(?:(?<=^)|(?<=[;{]))\s*((?:--)?[a-zA-Z][a-zA-Z0-9_-]*)\s*:\s*([^;{}]+);"
)
COMMENT = re.compile(r"/\*[\s\S]*?\*/")
DIMENSION = re.compile(r"(?<![\w-])(-?(?:\d+(?:\.\d+)?|\.\d+))(px|rem|em)\b", re.I)
DURATION = re.compile(r"(?<![\w-])(\d+(?:\.\d+)?|\.\d+)(ms|s)\b", re.I)
EASING = re.compile(r"\b(?:ease|ease-in|ease-out|ease-in-out|linear|cubic-bezier|steps)\s*(?:\(|\b)", re.I)

SPACING_PROPERTIES = re.compile(
    r"^(?:margin(?:-(?:top|right|bottom|left|block|inline|block-start|block-end|inline-start|inline-end))?"
    r"|padding(?:-(?:top|right|bottom|left|block|inline|block-start|block-end|inline-start|inline-end))?"
    r"|gap|row-gap|column-gap|border-radius|scroll-margin(?:-[a-z-]+)?|scroll-padding(?:-[a-z-]+)?)$",
    re.I,
)
MOTION_PROPERTIES = re.compile(
    r"^(?:transition|transition-duration|transition-delay|animation|animation-duration|animation-delay)$",
    re.I,
)
COLOUR_PROPERTIES = re.compile(
    r"^(?:color|background|background-color|border|border-(?:top|right|bottom|left)|"
    r"border-color|border-(?:top|right|bottom|left)-color|outline|outline-color|"
    r"box-shadow|text-shadow|fill|stroke|caret-color|accent-color|--[a-z0-9_-]+)$",
    re.I,
)

# CSS named colours. System colours, currentColor and transparent are deliberately
# excluded: they are environment/semantic references rather than palette literals.
NAMED_COLOURS = (
    "aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond "
    "blue blueviolet brown burlywood cadetblue chartreuse chocolate coral cornflowerblue "
    "cornsilk crimson cyan darkblue darkcyan darkgoldenrod darkgray darkgreen darkgrey "
    "darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon "
    "darkseagreen darkslateblue darkslategray darkslategrey darkturquoise darkviolet "
    "deeppink deepskyblue dimgray dimgrey dodgerblue firebrick floralwhite forestgreen "
    "fuchsia gainsboro ghostwhite gold goldenrod gray green greenyellow grey honeydew "
    "hotpink indianred indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon "
    "lightblue lightcoral lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey "
    "lightpink lightsalmon lightseagreen lightskyblue lightslategray lightslategrey "
    "lightsteelblue lightyellow lime limegreen linen magenta maroon mediumaquamarine "
    "mediumblue mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen "
    "mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin navajowhite "
    "navy oldlace olive olivedrab orange orangered orchid palegoldenrod palegreen "
    "paleturquoise palevioletred papayawhip peachpuff peru pink plum powderblue purple "
    "rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell "
    "sienna silver skyblue slateblue slategray slategrey snow springgreen steelblue tan "
    "teal thistle tomato turquoise violet wheat white whitesmoke yellow yellowgreen"
).split()
COLOUR_LITERAL = re.compile(
    r"#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})\b"
    r"|\b(?:rgb|rgba|hsl|hsla|hwb|lab|lch|oklab|oklch)\s*\("
    r"|\b(?:" + "|".join(NAMED_COLOURS) + r")\b",
    re.I,
)


def _normalise(value: str) -> str:
    return " ".join(value.strip().split())


def _without_css_variables(value: str) -> str:
    """Remove token references but retain fallbacks, which must also be tokenized."""
    output = []
    cursor = 0
    while True:
        start = value.find("var(", cursor)
        if start < 0:
            output.append(value[cursor:])
            break
        output.append(value[cursor:start])
        index = start + 4
        depth = 1
        comma = None
        while index < len(value) and depth:
            char = value[index]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            elif char == "," and depth == 1 and comma is None:
                comma = index
            index += 1
        if depth:
            output.append(value[start:])
            break
        if comma is not None:
            output.append(value[comma + 1:index - 1])
        else:
            output.append(" ")
        cursor = index
    return "".join(output)


def _mask_comments(css: str) -> str:
    """Replace comment characters with spaces while preserving every newline."""
    return COMMENT.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), css)


def _nonzero_dimension(value: str) -> bool:
    return any(float(match.group(1)) != 0 for match in DIMENSION.finditer(value))


def _nonzero_duration(value: str) -> bool:
    return any(float(match.group(1)) != 0 for match in DURATION.finditer(value))


def scan_stylesheet(css: str, path: str) -> list[dict[str, Any]]:
    """Return one line-addressable finding per offending declaration."""
    if path.replace("\\", "/") == GENERATED:
        return []
    clean = _mask_comments(css)
    findings: list[dict[str, Any]] = []
    for match in DECLARATION.finditer(clean):
        prop = match.group(1).lower()
        value = _normalise(match.group(2))
        inspect_value = _without_css_variables(value)
        kind = None
        if COLOUR_PROPERTIES.fullmatch(prop) and COLOUR_LITERAL.search(inspect_value):
            kind = "color"
        elif SPACING_PROPERTIES.fullmatch(prop) and _nonzero_dimension(inspect_value):
            kind = "spacing"
        elif MOTION_PROPERTIES.fullmatch(prop) and (
            _nonzero_duration(inspect_value) or EASING.search(inspect_value)
        ):
            kind = "motion"
        if kind is not None:
            findings.append({
                "path": path.replace("\\", "/"),
                "line": css.count("\n", 0, match.start()) + 1,
                "property": prop,
                "value": value,
                "kind": kind,
            })
    return findings


def _exception_key(item: dict[str, Any]) -> tuple[str, str, str]:
    return (item["path"], item["property"].lower(), _normalise(item["value"]))


def load_exceptions(path: Path = EXCEPTIONS_PATH) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read {path.relative_to(ROOT)}: {exc}") from None
    if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("exceptions"), list):
        raise ValueError("design/style-token-exceptions.json must contain schema 1 and an exceptions array")
    result = []
    seen = set()
    for index, item in enumerate(data["exceptions"]):
        if not isinstance(item, dict):
            raise ValueError(f"exception {index + 1} must be an object")
        if not all(isinstance(item.get(key), str) and item[key].strip()
                   for key in ("path", "property", "value", "reason")):
            raise ValueError(f"exception {index + 1} needs non-empty path, property, value and reason")
        relative = Path(item["path"])
        if (relative.is_absolute() or ".." in relative.parts
                or not item["path"].replace("\\", "/").startswith("src/kova/web_assets/")
                or relative.suffix != ".css" or item["path"].replace("\\", "/") == GENERATED):
            raise ValueError(f"exception {index + 1} must target a non-generated app stylesheet")
        count = item.get("count")
        if type(count) is not int or count < 1:
            raise ValueError(f"exception {index + 1} count must be a positive integer")
        if len(item["reason"].strip()) < 12:
            raise ValueError(f"exception {index + 1} reason must explain why a token cannot be used")
        row = {
            "path": item["path"].replace("\\", "/"),
            "property": item["property"].lower(),
            "value": _normalise(item["value"]),
            "count": count,
            "reason": item["reason"].strip(),
        }
        key = _exception_key(row)
        if key in seen:
            raise ValueError(f"duplicate exception for {key[0]}:{key[1]}={key[2]}")
        seen.add(key)
        result.append(row)
    return result


def audit(root: Path = ROOT, exceptions: list[dict[str, Any]] | None = None) -> list[str]:
    """Scan every packaged app stylesheet and enforce exact, non-growing exceptions."""
    allowed = load_exceptions(root / EXCEPTIONS_PATH.relative_to(ROOT)) if exceptions is None else exceptions
    files = sorted((root / "src/kova/web_assets").rglob("*.css"))
    findings: list[dict[str, Any]] = []
    for file in files:
        relative = file.relative_to(root).as_posix()
        if relative == GENERATED:
            continue
        findings.extend(scan_stylesheet(file.read_text(encoding="utf-8"), relative))

    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for finding in findings:
        grouped.setdefault(_exception_key(finding), []).append(finding)
    permitted = {_exception_key(item): item for item in allowed}
    errors: list[str] = []
    for key, occurrences in sorted(grouped.items()):
        exception = permitted.get(key)
        allowance = exception["count"] if exception else 0
        for finding in occurrences[allowance:]:
            errors.append(
                f"{finding['path']}:{finding['line']}: raw {finding['kind']} token "
                f"{finding['property']}: {finding['value']}"
            )
    for key, exception in sorted(permitted.items()):
        actual = len(grouped.get(key, []))
        if actual < exception["count"]:
            candidates = sorted({
                item["value"] for item in findings
                if item["path"] == exception["path"]
                and item["property"] == exception["property"]
            })
            detail = f"; current declarations: {candidates!r}" if candidates else ""
            errors.append(
                f"{exception['path']}: stale exception {exception['property']}={exception['value']} "
                f"(allowed {exception['count']}, found {actual}){detail}; remove or update it"
            )
    return errors


def main() -> int:
    try:
        exceptions = load_exceptions()
        failures = audit(exceptions=exceptions)
    except ValueError as exc:
        print(f"style token check: {exc}", file=sys.stderr)
        return 2
    if failures:
        for failure in failures:
            print(f"FAIL {failure}", file=sys.stderr)
        print(f"\n{len(failures)} style-token violation(s). Use a generated token or document a narrow exception.", file=sys.stderr)
        return 1
    print("style tokens ok: app colours, spacing, radii and motion use generated tokens or exact documented exceptions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
