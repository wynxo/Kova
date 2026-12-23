# Images

Kova can generate pictures with a local image model, or use an explicitly configured
OpenAI-compatible image server. Local generation is the default: Kova measures your hardware,
recommends a model that fits, and downloads it only after you choose it. Generated pictures are
saved in Kova Files/Images.

When a configured image server is active, Kova sends the prompt (and any supplied image input)
to that endpoint. The endpoint may be on another computer, so prompts and images can leave this
machine. Check the endpoint before using it. The Privacy setting **Local only** blocks a server
that is not a loopback address.

## Turn it on

1. Install the **Images** plugin from the Marketplace (`kova catalog install images`). It gives
   the model the `generate_image` tool and the `/imagine` command.
2. Pick a model. The native app's Images page, or `GET /images`, lists every model with how it
   fits this PC and marks the recommended one. Installing downloads and verifies it.
3. Get the engine: stable-diffusion.cpp's `sd-server`. Kova uses, in order, the program in
   `[images] engine`, a managed copy when this Kova pins one for your system, or `sd-server`
   on the PATH. Download a release from
   [stable-diffusion.cpp's releases](https://github.com/leejet/stable-diffusion.cpp/releases),
   then `kova config set images.engine /path/to/sd-server`.

Ask for a picture in any chat ("draw a lighthouse at dusk in watercolour") or run `/imagine`.
Kova asks before each picture, like any program it does not control, and shows it inline when
it's done. Pictures are PNGs in `Kova Files/Images`, each with a small `.json` beside it holding
the prompt, size, seed and model.

### Advanced settings in the native Images workspace

The Images composer keeps its simple prompt-and-shape workflow by default. Expand **Advanced
settings** to optionally provide:

- **Seed:** a whole number from 0 to 2147483647. Leave blank for a random seed; zero is valid.
- **Steps:** a whole number from 1 to 60. Leave blank to use the selected model's default.
- **Negative prompt:** a description of details to avoid, up to 2000 characters. Leave blank to omit it.

The main prompt is limited to 2000 characters as well. Invalid values are rejected before a
generation request is sent. The server validates them again, so other clients cannot bypass the
same limits. These engine-specific controls are shown only when the local image engine is active;
a configured external image server may use different generation parameters.

### Aspect ratios

The browser Images composer offers **Square**, **Portrait**, and **Landscape** presets. It only
offers ratios supported by the selected backend/model; the resolution selector then lists the
available pixel sizes for that ratio. Selecting a ratio never silently changes the active model.

### Markup-guided edits

Image editing is off by default. Kova's local Stable Diffusion adapter currently generates images
only. To use edits, configure an OpenAI-compatible image server that supports the Image API
`POST /v1/images/edits` markup field, then open Images → **Markup-guided editing**, choose a
supported GPT Image model, and explicitly enable the feature. Kova currently advertises
`gpt-image-2.6-sunburst` and `gpt-image-2.6-flare` for this path.

Choose an image in the gallery and press **Edit**. Draw over the part to change or circle an
object, write what to remove/add and what to preserve, then apply the edit. The browser sends the
original and a separate transparent PNG annotation at the same dimensions, plus the instruction.
It does not flatten the marks into the original, and does not upload the image until **Apply edit**.
The configured endpoint receives the source image, markup and instruction; the endpoint may be
remote. **Local only** blocks a non-loopback endpoint. The original gallery image is never
overwritten: each edit is saved as a new image, and its sidecar records the parent image name.

Markup-guided editing requires a PNG original and annotation, matching dimensions, an alpha
channel on the annotation, and at most 16,777,216 pixels. The selected endpoint remains responsible
for model availability, billing and the final edit quality; Kova verifies the response and stores
the new PNG locally.

## How the recommendation works

The same rules as local chat models: memory is reserved for the operating system and the display,
only the largest single GPU counts, and unknown memory or disk is never treated as a fit. Each
model is rated *fits comfortably*, *fits tightly* or *too big*, with the reason, and the
recommendation is the best model that fits. Without a GPU only the small models are offered,
with a speed warning.

| Model | Download | Needs | Licence |
| --- | --- | --- | --- |
| SDXS 512 | 0.7 GB | 2 GB VRAM, or a CPU | OpenRAIL++ |
| Stable Diffusion 1.5 | 1.8 GB | 3 GB VRAM, or a CPU (slow) | CreativeML OpenRAIL-M |
| Z-Image Turbo (compact) | 6.7 GB | 6 GB VRAM | Apache-2.0 |
| Z-Image Turbo (full quality) | 11.2 GB | 12 GB VRAM | Apache-2.0 |

Every file is pinned to a Hugging Face revision and its SHA-256 in `src/kova/image_gen.py`.
Downloads resume from a `.part` file and are only used once their exact length and checksum
match. A file two models share (Z-Image's VAE) is kept until neither needs it.

## The engine

### Local engine (default)

Kova starts `sd-server` on a free loopback port with the chosen model's files and defaults
(steps, guidance, size), waits for it to answer, and keeps it running for the next picture.
Switching models restarts it; stopping the server stops it. Per-picture seed, steps and a
negative prompt go to sd-server in its `<sd_cpp_extra_args>` field; Kova strips that tag from
anything you type so a prompt cannot change engine options. Its output goes to
`images/engine.log` in the Kova folder.

### Configured image server

`[images] server` selects an already-running OpenAI-compatible images server
(`POST /v1/images/generations`, answering with `b64_json`). In this mode, the local image model
catalog and local engine are not used. Requests go to the configured endpoint and may leave the
computer. **Local only** permits the configured server only when its address is loopback.

Seed, sampling-step overrides, and negative prompts are local-engine options; Kova does not
silently send or ignore them in configured-server mode. The server may apply its own settings.

Managed engine builds are pinned like the llama.cpp engine: a release's archive names, sizes and
SHA-256 digests, reviewed in source. Until a release is pinned, `ENGINE_BUILDS` is empty and Kova
uses the program you point it at.

## API

| Route | Purpose |
| --- | --- |
| `GET /images` | hardware, every model rated, the recommendation, the engine, the active model |
| `POST /images/models/{id}/install` | download and verify a model; SSE `progress`, `done`, `error` |
| `DELETE /images/models/{id}` | delete a model's files |
| `PUT /images/active` | choose the model that draws |
| `PATCH /images/settings` | explicitly opt in to markup edits on a configured server and select its edit model |
| `POST /images/edit` | multipart original gallery name, prompt and transparent PNG markup → a new saved image |
| `POST /images/generate` | `{"prompt", "size"?, "seed"?, "steps"?, "negative"?}` → the saved picture's row |
| `GET /images/gallery` | saved pictures, newest first, with optional edit lineage |
| `GET /images/files/{name}` · `DELETE …` | one picture |
