# Kova — five product redesign explorations

These are five deliberately different product and interaction models, not five color themes. They are static front-end explorations that reuse Kova's semantic design tokens and bundled typography.

## The five directions

1. **Command Deck** — conversation-first, with an always-visible run inspector for stages, agent work, context files and run controls.
2. **Canvas Workspace** — a project/file navigator beside the conversation and a first-class artifact canvas, with Preview, Manifest and History views.
3. **Mission Control** — an operations home for active missions, agent assignments, approval queues, progress and recent activity.
4. **Focus Reader** — a calmer reading surface for long answers, with trace disclosure, sources, session context and follow-up actions.
5. **Agent Flow Studio** — a visual task graph with dependencies, node selection, a node inspector and a live execution stream.

## Preview interactions

The prototype controls respond locally: concept switching, workspace tabs, mission filters and selection, trace disclosure, graph-node inspection, action toasts and a demo composer. They do not call the Kova API, execute tools, change files or send prompts to a model.

## Screenshots

The Redesign previews GitHub Actions workflow renders each concept at 1600 × 1050 in Chromium, smoke-tests its primary interaction, and uploads five PNGs plus an overview contact sheet as the kova-five-redesigns artifact.

## Run locally

    uv run --locked --group visual playwright install chromium
    uv run --locked --group visual python scripts/capture_redesign_previews.py

The pages load Kova's generated semantic tokens and bundled Geologica / Martian Mono fonts directly from the repository. No remote assets or external services are used.
