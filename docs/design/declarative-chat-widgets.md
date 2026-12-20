# Opt-in declarative chat widgets

Closes #496.

## Goal
Allow models to request rich interactive UI inside chat messages without executing model-generated scripts or markup.

## Versioned format
A widget message carries a schema version, registered component type, validated props, and optional registered action references. Initial types: status/card panels, tables, charts, forms/inputs, and progress/task panels. Unknown versions/components fall back to safe text.

## Settings
- Master enable/disable switch (disabled by default for beta).
- Auto-generate vs explicit user request.
- Allowed component types.
- Per-chat overrides.
- Theme/density preferences.

## Security
Declarative JSON only: no arbitrary HTML, JavaScript, CSS, eval, or executable URLs. Validate schema, payload size, nesting and values on server and client. Actions reference registered Kova capabilities and obey existing authorization/approval checks. Rendering itself never executes tools. Disabled widgets fall back to ordinary text or an unsupported-widget notice.

## Implementation
1. Define/version schema and component registry.
2. Add settings and per-chat override resolution.
3. Integrate renderer into shared web/desktop chat UI.
4. Route registered actions through existing permission gates.
5. Add user-installed extensions only after built-in validation is stable.

## Acceptance
- Disabled widgets never mount interactive controls.
- Invalid schemas, unknown components, oversized payloads and unregistered actions are rejected.
- No arbitrary markup/script executes.
- Keyboard navigation and accessible labels are tested.
- Existing Markdown rendering is unchanged.