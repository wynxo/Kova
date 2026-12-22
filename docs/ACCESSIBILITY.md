# Accessibility checks

This page is the maintainer checklist for the web UI and Electron-rendered web UI. It is an engineering aid, **not a claim that Kova has completed a WCAG 2.2 AA audit or is certified conformant**. The native Rune client is outside the browser automation described here and needs its own review.

## Automated checks in CI

| Check | What it exercises | What it does not prove |
|---|---|---|
| `tests/test_tokens_contrast.py` | Theme token pairs, contrast calculations, generated theme output and regressions in the shared semantic palette. | Contrast of every rendered component, user-supplied theme, plugin surface, image or translucent composition. |
| `tests/visual/test_target_sizes.py` | Effective target sizes (24 CSS px for pointer targets, 44 CSS px for touch layouts), visible focus, keyboard operation of side-panel tabs, and focus containment/restoration for measured dialogs. | That every workflow is usable with every assistive technology or that every page has a correct reading order. |
| `tests/visual/test_zoom_reflow.py` | Start screen and replies at desktop, 200%-equivalent width, and 320 CSS px; long unbroken content and the chat-options sheet. | Every route at every zoom level or every possible user text-spacing override. |
| `tests/visual/test_forced_colors.py` | Visible control boundaries, icons, focus rings and selected/running states under Chromium forced-colors emulation. | Native OS high-contrast rendering on every platform and all third-party/plugin content. |

The full Python suite also checks the semantic CSS boundary and other UI invariants. A green run is evidence for these specific checks only; it is not a blanket WCAG pass.

### Run locally

Run the regular tests and token checks:

```sh
uv run pytest -q
python scripts/build_tokens.py --check
```

Install the optional visual dependencies once:

```sh
uv sync --locked --group visual
uv run --locked --group visual playwright install chromium
```

Run the live Images capture used by the visual workflow, followed by the remaining visual suite:

```sh
KOVA_VISUAL_REQUIRED=1 uv run --locked --group visual pytest -q -m visual \
  tests/visual/test_snapshots.py::test_capture_live_images_workspace

KOVA_VISUAL_REQUIRED=1 uv run --locked --group visual pytest -q -m visual \
  tests/visual -k "not capture_live_images_workspace"
```

Use the pinned Playwright CI image for authoritative screenshot comparisons. See [CONTRIBUTING.md](../CONTRIBUTING.md#visual-snapshots).

## Manual keyboard walkthrough

Run this against a throwaway Kova home and a test conversation. Repeat in both light and dark themes.

1. **Basic focus order.** Starting at the message composer, use `Tab` and `Shift+Tab` through the header, sidebar, workspace controls, transcript actions and composer. Every interactive control must be reachable, have a visible focus indicator, and have an understandable accessible name. Focus must not disappear behind an overlay.
2. **Command palette and pane navigation.** Open the command palette with `Mod+K`, search for an action, run it, and close with `Escape`. Use `F6` and `Shift+F6` to move between panes; verify the destination is announced and focus stays visible.
3. **Side panel.** Open a panel, switch tabs with the arrow keys and `Home`/`End`, close a tab with `Delete`, and hide the panel with `Escape`. Verify that the conversation or the original opener receives focus afterward. When the Tools dock is present, check that its pressed state follows the active panel tab rather than the last tool clicked.
4. **Dialogs and sheets.** Open each modal surface from its normal entry point. `Tab` and `Shift+Tab` must stay inside the topmost dialog; `Escape` must close a dismissible dialog and return focus to its opener. Confirm that non-modal side panels are not announced as modal on desktop and that the phone sheet is modal.
5. **Approvals.** Trigger a tool approval in a test chat. Reach the details, input and each decision with the keyboard. Activate both an allow action and Deny with `Enter` or `Space`; confirm the result is visible and focus remains in a sensible place.
6. **No pointer requirement.** Complete a short chat, open Settings, change a setting, open a side panel, and dismiss an overlay without using the mouse. Check that shortcuts do not fire while typing in text fields unless the shortcut is explicitly intended there.

## Manual visual and assistive-technology checks

- **Zoom and reflow:** test at 200% browser zoom and at a 320 CSS px viewport. There must be no lost controls, clipped text, or page-level horizontal scrolling.
- **Text spacing:** apply the WCAG text-spacing overrides (line height 1.5×, paragraph spacing 2×, letter spacing 0.12× font size, word spacing 0.16× font size). Confirm content remains available and controls do not overlap.
- **Forced colors / high contrast:** test with the operating system's high-contrast mode, not only Chromium emulation. Focus, selected, disabled, warning and error states must remain distinguishable without relying on color alone.
- **Reduced motion:** enable the operating system's reduced-motion preference, then exercise the app's Full, Reduced and Off choices. No essential information may depend on animation; Reduced and Off must not produce unnecessary movement.
- **Screen reader:** test the web UI with NVDA plus Firefox or Chromium on Windows and VoiceOver plus Safari on macOS. Check landmarks, heading order, button names, tab selected state, expanded/collapsed state, form labels, validation errors, approval status and activity changes. Streaming transcript text should not be announced character-by-character; phase changes should be announced once.
- **Theme and content variation:** repeat key checks in every bundled theme and with long messages, code blocks, empty states, errors, loading states and approval states. Plugin-provided UI needs its own permission and accessibility review before it is trusted.

## Recording findings

Record only checks that were actually performed. Include the build/commit, operating system, browser, theme, zoom, assistive technology (if any), result and a reproducible route to the issue. Do not write “WCAG 2.2 AA passed” based solely on CI.

| Date | Build / commit | OS and browser | Theme / zoom | Assistive technology | Result / issue links |
|---|---|---|---|---|---|
| Not yet recorded | — | — | — | — | Manual verification remains outstanding. |

## Current limits

- Automated contrast checks evaluate the shared semantic token manifest; they do not measure every runtime surface or custom theme.
- Browser tests do not replace testing with a real screen reader, keyboard-only use on each supported desktop OS, or review of plugin content.
- The native Rune app is not covered by the Playwright tests above.
- A release should not be described as fully audited until the manual checks have been performed and findings have been triaged.
