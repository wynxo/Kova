# AI platform roadmap

This document records the current Kova AI architecture and a staged path for expanding it. It deliberately separates shipped foundations from proposed work: Kova already has local text inference, local image generation, a native Images workspace, and a plugin that exposes image generation in chat. New work should extend those foundations rather than create parallel managers.

## Current foundations

| Area | Already in Kova | Main gaps |
| --- | --- | --- |
| Text inference | Ollama integration; managed llama.cpp `llama-server`; OpenAI-compatible custom/local providers; explicit model install and removal; hardware-fit estimates; managed process ownership and health checks | A shared runtime lifecycle contract; broader runtime support; richer runtime telemetry and queue controls |
| Image generation | Local `stable-diffusion.cpp` `sd-server`; pinned model artifacts and SHA-256 verification; hardware-based recommendations; PNG gallery and JSON sidecars; native Images workspace; optional OpenAI-compatible image server | Hosted first-party API adapter; ComfyUI workflows; editing/reference inputs; browser workspace parity; multiple backend abstraction |
| Plugins | `kova-plugin.toml`; skills, slash commands, MCP servers and permission rules; install preview/confirmation; checksum-pinned catalog; Images plugin adds `generate_image` to chat | Declarative capability contributions for model/image providers; explicit permission/destination manifests; compatibility and update-diff UX |
| Model capabilities | Provider capability registry already gates vision, tool use, reasoning, steering and connection features | Separate image generation/editing, audio input/output, structured output, and model-specific capability metadata |
| UI | Token-based design system; native Images page; responsive chat/settings; visual and smoke tests | Better browser parity for specialized workspaces; more end-to-end failure/reconnect tests; consistent activity/progress surfaces |

Relevant implementation entry points:
- `src/kova/local_models.py`, `src/kova/managed_engine.py`, and `src/kova/local_model_routes.py` for local text models.
- `src/kova/image_gen.py`, `src/kova/image_routes.py`, and `docs/IMAGES.md` for image generation.
- `src/kova/providers.py` and `src/kova/model_adapters.py` for provider capabilities and wire formats.
- `src/kova/plugins.py` and `docs/EXTENSIONS.md` for extensions.
- `docs/DESIGN.md` and `design/tokens.json` for UI design constraints.

## Recommended architecture

### 1. Keep the model/runtime layer separate from capabilities

A runtime starts and manages inference; a provider adapter translates Kova requests into a backend's protocol; a capability declaration tells the UI and agent what that model can do. These are related but not interchangeable.

Recommended request path:

```text
Chat / Images workspace
        |
Capability negotiation (provider + model + mode)
        |
Provider adapter (OpenAI-compatible, Responses, Ollama, etc.)
        |
Runtime manager (managed llama.cpp, Ollama, optional MLX)
        |
Local process or explicitly configured remote endpoint
```

The existing managed llama.cpp process manager is a good starting point. Do not replace it with a new generic engine abstraction until the interface can preserve its strict process-ownership checks, single-operation install lock, model-fit rules, readiness probe, and shutdown behavior.

### 2. Build image generation as a backend capability

Kova's local image engine should remain the default. Add adapters around the current `image_gen.generate` path rather than moving image handling into the chat provider class.

Suggested backends:

- **Local stable-diffusion.cpp:** retain as the default offline-capable backend, with pinned artifacts and explicit model downloads.
- **ComfyUI:** optional user-configured endpoint and user-selected workflow. It is valuable when users need graph workflows, model families, LoRAs, masks, video, or reusable pipelines. Never scan the LAN or infer an endpoint.
- **Hosted GPT Image API:** optional, explicitly selected, credentialed through the existing provider secret store, with a clear remote-data warning and strict Local only enforcement. Current official docs describe GPT Image 2.6 Sunburst and Flare, complexity control, markup-guided edits, SVG/GIF output, and partial-image streaming. Keep the direct Image API and the Responses API image tool as separate integration shapes.
- **Plugin backend:** a plugin may contribute an MCP tool or a future constrained backend adapter, but it must declare network destinations, auth needs, capabilities, and local/remote processing. Installing a plugin must never silently start a server or send an image.

Keep the backend contract small: capability description, generation/edit request, progress, cancellation, and a normalized asset result. Do not pretend every backend supports seeds, negative prompts, masks, multi-image output, or editing.

Separate two hosted integration shapes rather than flattening them into one generic HTTP call:

- **Image API adapter:** direct `/v1/images/generations` and `/v1/images/edits` requests. GPT Image 2.6 Sunburst/Flare document quality (`low` through `max`), complexity (`low`, `medium`, `high`), custom dimensions, background control, PNG/JPEG/WebP, SVG, animated GIF, reference images, masks, and markup-guided edits. Preserve the actual media type rather than assuming every result is a PNG.
- **Responses API image tool:** conversational/model-directed generation and editing with model-selected behavior, image inputs/outputs in context, revised prompts, and streamed partial-image events. The Images API can also stream 0–3 partial images. Kova's event protocol should distinguish partial previews from the final immutable asset and must never let a partial image masquerade as a completed result.

The upstream docs identify GPT Image 2.6 Sunburst and Flare as the newer options for detailed visual work and faster iteration. They document that `gpt-image-1` was shut down on October 23, 2026; new adapters must not target retired model IDs. GPT Image 2.6 features and output formats must be capability-gated against the selected model and endpoint, not guessed from a family name.

For multi-turn edits, make retention explicit. The upstream API documents continuing edits by request ID in supported configurations and an encrypted edit-state path for Zero Data Retention projects. Kova should not silently persist hosted image state; expose the data-retention choice, honor provider/project policy, and let users clear retained state.

### 3. Evolve the plugin system without weakening its trust model

Today, plugins are data-first bundles of skills, commands, MCP servers, and permission rules. This is safer than importing arbitrary Python modules from a plugin directory.

Preferred extension path:
1. Keep skills-only plugins for workflows that need no new executable behavior.
2. Use MCP tools for external services and controlled actions.
3. Add optional UI only when a person must inspect, compare, edit, or confirm structured results.
4. If native provider/runtime adapters are ever allowed, use a separately versioned manifest, explicit capability allowlist, permission review, and compatibility checks. Never grant a plugin access to provider credentials or the app token by default.

### 4. Extend capability metadata, not provider-name conditionals

The existing provider registry is the correct central point. Extend it with distinct capabilities such as `image_input`, `image_generation`, `image_editing`, `audio_input`, `audio_output`, `structured_output`, and `embeddings`. Capabilities should be declared by the adapter/provider/model metadata and intersected with the current chat mode. Unknown capabilities must remain unavailable.

### 5. Treat UI polish as product reliability

Use the existing design tokens and component gallery. Prioritize:
- consistent loading, progress, empty, error, retry, and cancelled states;
- visible provider/model and local-vs-remote destination before generation;
- keyboard and screen-reader access for image controls and job activity;
- responsive parity between native and browser Images workspaces;
- SSE reconnect and deduplication tests so tool or generation actions cannot run twice;
- visual regression fixtures using stub providers and throwaway Kova homes.

## Staged delivery

### Stage A — reliability and contracts
- Bound image-server response bytes before JSON/base64 decoding.
- Add a backend contract around the existing local and OpenAI-compatible image paths.
- Expand provenance metadata while preserving existing sidecars.
- Add tests for cancellation, malformed responses, unsupported capabilities, and reconnects.
- Keep Kova's tool approval/permission system authoritative; do not silently enable llama-server's own host tools or MCP.

### Stage B — useful image backends
- Add an optional hosted image API adapter using configured credentials and explicit remote consent.
- Add ComfyUI through a configured endpoint and workflow, with progress and cancellation.
- Add image edits and reference inputs only where the backend declares support.
- Integrate the Responses API image-generation tool separately from direct Image API calls, including partial previews and multi-turn edit state.
- Preserve SVG/GIF and other supported media types in the asset model rather than coercing everything to PNG.
- Bring the Images workspace to browser/native parity.

### Stage C — local inference breadth
- Unify lifecycle concepts across Ollama and managed llama.cpp without losing backend-specific safety.
- Evaluate current llama.cpp server capabilities against the pinned build before exposing Responses/Anthropic-compatible routes, reranking, parallel decoding, continuous batching, multimodal image/audio/video input, constrained output, speculative decoding, or monitoring.
- Evaluate llama-server router mode for multiple verified local models behind one managed endpoint; preserve the current single-model manager as a fallback until process ownership and admission controls are proven.
- Evaluate llama-server router mode for multiple verified local models behind one managed endpoint; preserve the current single-model manager as a fallback until process ownership and admission controls are proven.
- Evaluate llama-server's opt-in resumable SSE replay protocol for local inference, while keeping Kova's own event IDs and authorization as the source of truth.
- Compare upstream server sleep mode with Kova's existing idle-unload policy before exposing it.
- Evaluate the experimental on-disk prompt cache only behind explicit opt-in, strict KOVA_HOME confinement, restrictive permissions, bounded size, and a clear warning that cache files contain readable prompt tokens.
- Add optional MLX support for Apple Silicon as a platform-specific backend.
- Add explicit custom local endpoint registration and read-only diagnostics; do not perform network discovery.

### Stage D — plugin ecosystem
- Version the plugin capability manifest.
- Let plugins expose provider/image tools through MCP first.
- Add UI resources only for workflows that benefit from interactive inspection.
- Show permission changes and destination changes before plugin updates.
- Keep provider credentials in Kova's secret store and never hand them to plugin UI.

## External references

- [OpenAI image generation guide](https://developers.openai.com/api/docs/guides/image-generation): GPT Image 2.6, complexity control, partial-image streaming, markup-guided edits, SVG/GIF output, and Image API generation/edit endpoints.
- [OpenAI image generation tool guide](https://developers.openai.com/api/docs/guides/tools-image-generation): model-directed Responses API image generation/editing, tool-call events, and supported model requirements.
- [OpenAI plugin architecture](https://developers.openai.com/plugins/concepts/plugins): plugins combine skills, MCP servers, and optional UI resources.
- [MCP server guide](https://developers.openai.com/plugins/build/mcp-server): build controlled server-backed tools before adding UI.
- [MCP Apps UI guide](https://developers.openai.com/plugins/build/chatgpt-ui): optional UI resources over the MCP Apps bridge.
- [llama.cpp server documentation](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md): OpenAI-compatible chat-completions, Responses and embeddings routes, Anthropic Messages compatibility, reranking, parallel decoding, continuous batching, multimodal input, constrained JSON, tool calling, speculative decoding, monitoring, and router mode.
- [llama.cpp multimodal documentation](https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md): current multimodal input coverage for image, audio and video; treat it as experimental and verify model/projector compatibility.
- [llama.cpp server development documentation](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README-dev.md): router internals and the opt-in resumable SSE replay buffer protocol. This is implementation-level documentation; feature-gate against the exact pinned build.
- [llama.cpp server sleep mode and prompt cache](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md): sleep after inactivity and the experimental on-disk prompt cache. The cache stores prompt tokens in readable local files, so privacy safeguards are mandatory.
- [stable-diffusion.cpp server documentation](https://github.com/leejet/stable-diffusion.cpp/tree/master/examples/server): image/video model workflows, API families, model management, and native request schemas.
- [ComfyUI](https://github.com/comfy-org/ComfyUI): modular local workflows, API integration, custom nodes, and multiple image/video/audio/3D model families.
- [Comfy API v2 SDK guide](https://docs.comfy.org/development/api-development/sdks): versioned workflow API, Python/TypeScript clients, assets, durable jobs, live events, and self-hosted proxy setup.
- [ComfyUI workflow API format](https://docs.comfy.org/development/api-development/workflow-api-format): exportable API-format workflow JSON rather than the regular editor save format.

## Related Kova work

- [#514 — Image backend contract](https://github.com/wynxo/Kova/issues/514)
- [#515 — Hosted image API adapter](https://github.com/wynxo/Kova/issues/515)
- [#576 — Conversational Responses API image generation](https://github.com/wynxo/Kova/issues/576)
- [#516 — ComfyUI backend](https://github.com/wynxo/Kova/issues/516)
- [#517 — Browser Images workspace](https://github.com/wynxo/Kova/issues/517)
- [#518 — Image editing/reference workflows](https://github.com/wynxo/Kova/issues/518)
- [#520 — Plugin image backends](https://github.com/wynxo/Kova/issues/520)
- [#521 — Multimodal capability metadata](https://github.com/wynxo/Kova/issues/521)
- [#522 — Runtime lifecycle management](https://github.com/wynxo/Kova/issues/522)
- [#523 — Modern llama.cpp capabilities](https://github.com/wynxo/Kova/issues/523)
- [#577 — llama-server router mode](https://github.com/wynxo/Kova/issues/577)
- [#578 — llama-server sleep mode](https://github.com/wynxo/Kova/issues/578)
- [#579 — opt-in disk prompt cache](https://github.com/wynxo/Kova/issues/579)
- [#524 — MLX backend](https://github.com/wynxo/Kova/issues/524)
- [#568 — Bound image-generation responses](https://github.com/wynxo/Kova/issues/568)

This roadmap is intentionally incremental. Each backend and UI surface should ship behind explicit user choice, with deterministic tests and no surprise network access or model downloads.
