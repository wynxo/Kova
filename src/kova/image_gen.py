"""Image generation (#421): select a declared backend, generate, and save locally.

Three parts, each small:

* **Models.** A short curated list of text-to-image models that
  stable-diffusion.cpp runs, each pinned to a Hugging Face revision with the
  SHA-256 of every file. :func:`rate` estimates fit against the measured
  hardware with the same rules as chat models (reserves for the OS and
  display, the largest single GPU, unknown memory never counts as a fit), and
  :func:`recommend` picks the best one that fits.
* **Backends.** `ImageBackend` separates capability reporting and request/result
  metadata from provider details. The local adapter drives stable-diffusion.cpp's
  `sd-server` on loopback; the configured OpenAI-compatible server is a separate
  adapter and is never selected unless `[images] server` is set by the user.
* **Pictures.** Each result is validated as a bounded PNG and saved in
  `<files>/Images` with a JSON sidecar. When server mode is selected, the prompt
  is sent to that configured endpoint, which may be remote; the saved gallery
  remains local.

Downloads reuse :func:`kova.engine_downloads.download`: resumable `.part`
files, exact length and SHA-256 before a file is used. Local only blocks
non-loopback downloads and any non-loopback generation request.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import platform
import re
import secrets
import shutil
import socket
import stat
import subprocess
import time
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

import httpx
import psutil

from kova import egress
from kova.privacy import is_loopback_url
from kova import engine_downloads as downloads
from kova.config import Config
from kova.engine_downloads import Artifact
from kova.local_models import LocalModelError
from kova.tools.system_info import hardware_profile

GIB = 1024 ** 3
DISK_RESERVE = 2 * GIB
GPU_RESERVE = GIB
RAM_RESERVE = 2 * GIB
#: Loading a model the first time reads gigabytes from disk.
START_TIMEOUT = 300
GENERATE_TIMEOUT = 600
MAX_PROMPT = 2_000
#: PNG files only; a server answering with anything else is refused.
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
#: The largest image Kova accepts back from a server.
MAX_IMAGE_BYTES = 40 * 1024 * 1024
#: Bound decoder allocations for browser and native previews.
MAX_IMAGE_DIMENSION = 8192
MAX_IMAGE_PIXELS = 40_000_000
MAX_EDIT_PIXELS = 16_777_216
EDIT_MODELS = ('gpt-image-2.6-sunburst', 'gpt-image-2.6-flare')
#: JSON/base64 overhead plus a small allowance for response metadata.
MAX_IMAGE_RESPONSE_BYTES = ((MAX_IMAGE_BYTES + 2) // 3) * 4 + 64 * 1024
#: The folder inside Kova Files where pictures are saved.
IMAGES_FOLDER = "Images"
_NAME = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}-[a-z0-9-]{1,40}(-[0-9]+)?\.png\Z")
_EXTRA_TAG = re.compile(r"</?sd_cpp_extra_args>", re.IGNORECASE)


class ImageGenError(LocalModelError):
    """An actionable image-generation failure, safe to show the user."""


def _hf(repo: str, revision: str, path: str, size: int, sha256: str) -> Artifact:
    return Artifact(f"https://huggingface.co/{repo}/resolve/{revision}/{path}",
                    path.rsplit("/", 1)[-1], size, sha256)


@dataclass(frozen=True)
class ImageModel:
    """One curated model: its files, the memory it needs and how to drive it."""
    id: str
    name: str
    about: str
    #: ``(sd-server option, file)``: ``--model`` for single-file checkpoints,
    #: ``--diffusion-model``/``--llm``/``--vae`` for split ones.
    files: tuple[tuple[str, Artifact], ...]
    vram_bytes: int
    ram_bytes: int
    #: Small enough that CPU-only generation finishes in reasonable time.
    cpu_ok: bool
    steps: int
    cfg_scale: float
    size: int
    sizes: tuple[str, ...]
    license: str
    license_url: str
    speed: str
    extra_args: tuple[str, ...] = ()

    @property
    def download_bytes(self) -> int:
        return sum(artifact.size for _, artifact in self.files)


_Z_VAE = _hf("Comfy-Org/Z-Image-Turbo", "6fc90a3b1b653e935a0d175e260736de25b84df5",
             "split_files/vae/ae.safetensors", 335_304_388,
             "afc8e28272cd15db3919bacdb6918ce9c1ed22e96cb12c4d5ed0fba823529e38")
_SQUARE_SMALL = ("512x512", "512x768", "768x512")
_SQUARE_LARGE = ("1024x1024", "768x1024", "1024x768", "768x768", "512x512")

#: Ordered from lightest to best; :func:`recommend` takes the last that fits.
# Memory figures are rounded up from the file sizes plus working memory at the
# default size; they are estimates for choosing, not promises about peak use.
CATALOG: tuple[ImageModel, ...] = (
    ImageModel(
        "sdxs-512", "SDXS 512", "Tiny one-step model: a rough picture in seconds, even without a GPU.",
        (("--model", _hf("concedo/sdxs-512-tinySDdistilled-GGUF", "3144d898d61492f8382ffcabec055733fc5b2a0e",
                         "sdxs-512-tinySDdistilled_Q8_0.gguf", 682_847_200,
                         "409ab23582ee074c6b9d5395784fc0741b0599fb9d138686c69087c71678eb6a")),),
        vram_bytes=2 * GIB, ram_bytes=3 * GIB, cpu_ok=True, steps=1, cfg_scale=1.0, size=512,
        sizes=_SQUARE_SMALL, license="OpenRAIL++",
        license_url="https://huggingface.co/akleine/sdxs-512", speed="seconds on a GPU, under a minute on a CPU"),
    ImageModel(
        "sd15", "Stable Diffusion 1.5", "The classic all-rounder at 512 px; huge community know-how for prompts.",
        (("--model", _hf("second-state/stable-diffusion-v1-5-GGUF", "031b5f5df991f511b3f5fa8fed6d99048ababb69",
                         "stable-diffusion-v1-5-pruned-emaonly-Q8_0.gguf", 1_763_578_176,
                         "d0555243938c62faeefb4ac93f6c7a053ad373a4290c5256bce229aeb193bf94")),),
        vram_bytes=3 * GIB, ram_bytes=5 * GIB, cpu_ok=True, steps=20, cfg_scale=7.0, size=512,
        sizes=_SQUARE_SMALL, license="CreativeML OpenRAIL-M",
        license_url="https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5",
        speed="a few seconds on a GPU, a few minutes on a CPU"),
    ImageModel(
        "z-image-turbo-q4", "Z-Image Turbo (compact)", "Sharp, modern 1024 px pictures that follow long prompts and draw text.",
        (("--diffusion-model", _hf("leejet/Z-Image-Turbo-GGUF", "c61c0e422dc8b541b7548cf33a4ef8302b0f8085",
                                   "z_image_turbo-Q4_K.gguf", 3_864_250_304,
                                   "14b375ab4f226bc5378f68f37e899ef3c2242b8541e61e2bc1aff40976086fbd")),
         ("--llm", _hf("unsloth/Qwen3-4B-Instruct-2507-GGUF", "a06e946bb6b655725eafa393f4a9745d460374c9",
                       "Qwen3-4B-Instruct-2507-Q4_K_M.gguf", 2_497_281_120,
                       "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597")),
         ("--vae", _Z_VAE)),
        vram_bytes=6 * GIB, ram_bytes=10 * GIB, cpu_ok=False, steps=8, cfg_scale=1.0, size=1024,
        sizes=_SQUARE_LARGE, license="Apache-2.0",
        license_url="https://huggingface.co/Tongyi-MAI/Z-Image-Turbo",
        speed="10–30 seconds on a mid-range GPU", extra_args=("--offload-to-cpu",)),
    ImageModel(
        "z-image-turbo-q8", "Z-Image Turbo (full quality)", "The same model at near-full precision, for GPUs with room to spare.",
        (("--diffusion-model", _hf("leejet/Z-Image-Turbo-GGUF", "c61c0e422dc8b541b7548cf33a4ef8302b0f8085",
                                   "z_image_turbo-Q8_0.gguf", 6_577_440_704,
                                   "df1c5baa86d1398c979495a6072dbcee79444fdb884a2445582ba0769c44e9a1")),
         ("--llm", _hf("unsloth/Qwen3-4B-Instruct-2507-GGUF", "a06e946bb6b655725eafa393f4a9745d460374c9",
                       "Qwen3-4B-Instruct-2507-Q8_0.gguf", 4_280_405_600,
                       "391c1e410fd9f4cf2de2b510273b56a84c19ce18f4fa3bfb3774031dac4ef068")),
         ("--vae", _Z_VAE)),
        vram_bytes=12 * GIB, ram_bytes=16 * GIB, cpu_ok=False, steps=8, cfg_scale=1.0, size=1024,
        sizes=_SQUARE_LARGE, license="Apache-2.0",
        license_url="https://huggingface.co/Tongyi-MAI/Z-Image-Turbo",
        speed="5–20 seconds on a large GPU"),
)


def get_model(model_id: str) -> ImageModel:
    for model in CATALOG:
        if model.id == model_id:
            return model
    raise ImageGenError("Choose an image model from the list.")


# ---------------------------------------------------------------------------
# Fit and recommendation
# ---------------------------------------------------------------------------

def rate(model: ImageModel, profile: dict, *, cpu: bool = False, check_disk: bool = True,
         installed: bool = False) -> dict:
    """Estimate fit with explicit reserves; unknown resources never imply fit."""
    result = {"rating": "too-big", "reason": "", "cpu": cpu}
    free = profile.get("free_disk")
    if check_disk and not installed:
        if free is None:
            result["reason"] = "Free disk space could not be measured."
            return result
        if free < model.download_bytes + DISK_RESERVE:
            need = model.download_bytes + DISK_RESERVE - free
            result["reason"] = f"Not enough disk space: free {_gib(need)} more."
            return result
    ram = profile.get("ram_bytes")
    if ram is None or ram < model.ram_bytes + RAM_RESERVE:
        result["reason"] = "Not enough memory (RAM) for this model plus the operating system."
        return result
    if cpu:
        if not model.cpu_ok:
            result["reason"] = "Too slow without a graphics card; choose a smaller model."
            return result
        budget, needed = ram - RAM_RESERVE, model.ram_bytes
        warning = "Runs on the processor, which is slower. "
    else:
        vram = profile.get("vram_bytes")
        if not vram:
            result["reason"] = "No graphics memory was measured."
            return result
        budget, needed = vram - GPU_RESERVE, model.vram_bytes
        warning = ""
    if budget < needed:
        result["reason"] = "Needs more graphics memory than this PC has." if not cpu else \
            "Needs more memory than this PC has free."
        return result
    tight = budget < needed * 1.5
    result["rating"] = "fits-tightly" if tight else "fits-comfortably"
    result["reason"] = warning + ("Little room to spare; close other heavy apps. " if tight else "") + \
        f"Expect {model.speed}."
    return result


def _gib(size: int) -> str:
    return f"{size / GIB:.1f} GB"


def recommend(rows: list[dict]) -> str | None:
    """The best model that fits: the last fitting one in catalog order.

    A model that fits comfortably beats a better one that only fits tightly
    when the better one is a mere precision upgrade of the same model.
    """
    fitting = [row for row in rows if row["rating"] != "too-big"]
    if not fitting:
        return None
    best = fitting[-1]
    comfortable = [row for row in fitting if row["rating"] == "fits-comfortably"]
    if best["rating"] == "fits-tightly" and comfortable:
        family = best["id"].rsplit("-", 1)[0]
        if comfortable[-1]["id"].startswith(family):
            best = comfortable[-1]
    return best["id"]


def measure(cfg: Config) -> dict:
    """Hardware for image models: disk is measured where models are stored."""
    folder = models_dir(cfg)
    probe = folder if folder.exists() else cfg.home
    return hardware_profile(str(probe))


def catalog(cfg: Config, profile: dict) -> dict:
    """Every model rated for this PC, with the recommendation and install state."""
    cpu = not profile.get("vram_bytes")
    rows = []
    done = installed_models(cfg)
    for model in CATALOG:
        rows.append({
            "id": model.id, "name": model.name, "about": model.about,
            "download_bytes": model.download_bytes, "license": model.license,
            "license_url": model.license_url, "size": model.size, "sizes": list(model.sizes),
            "installed": model.id in done,
            **rate(model, profile, cpu=cpu, installed=model.id in done),
        })
    return {"models": rows, "recommended": recommend(rows), "cpu": cpu}


# ---------------------------------------------------------------------------
# Files on disk
# ---------------------------------------------------------------------------

def root(cfg: Config) -> Path:
    return Path(cfg.home) / "images"


def models_dir(cfg: Config) -> Path:
    return root(cfg) / "models"


def output_dir(cfg: Config) -> Path:
    return Path(cfg.files_path) / IMAGES_FOLDER


def _safe_output_dir(cfg: Config, *, create: bool = False) -> Path | None:
    """Resolve the managed Images folder without following a symlink at that level."""
    folder = output_dir(cfg)
    try:
        if create:
            if folder.exists() or folder.is_symlink():
                if not stat.S_ISDIR(folder.lstat().st_mode):
                    return None
            else:
                folder.mkdir(parents=True, exist_ok=True)
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode):
            return None
        parent = folder.parent.resolve(strict=True)
        resolved = folder.resolve(strict=True)
        if resolved.parent != parent:
            return None
        return resolved
    except (OSError, RuntimeError):
        return None


def _state_path(cfg: Config) -> Path:
    return root(cfg) / "state.json"


def _state(cfg: Config) -> dict:
    try:
        data = json.loads(_state_path(cfg).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(cfg: Config, data: dict) -> None:
    path = _state_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2))
    os.replace(temporary, path)


def _file(cfg: Config, artifact: Artifact) -> Path:
    return models_dir(cfg) / artifact.name


def _safe_model_directory(cfg: Config, *, create: bool = False) -> Path | None:
    """Return the real managed model directory, refusing symlinked path components."""
    image_root, directory = root(cfg), models_dir(cfg)
    try:
        if create:
            if image_root.exists() or image_root.is_symlink():
                if not stat.S_ISDIR(image_root.lstat().st_mode):
                    return None
            else:
                image_root.mkdir(parents=True, exist_ok=True)
            if directory.exists() or directory.is_symlink():
                if not stat.S_ISDIR(directory.lstat().st_mode):
                    return None
            else:
                directory.mkdir()
        image_info = image_root.lstat()
        model_info = directory.lstat()
        if not stat.S_ISDIR(image_info.st_mode) or not stat.S_ISDIR(model_info.st_mode):
            return None
        image_real = image_root.resolve(strict=True)
        model_real = directory.resolve(strict=True)
        if model_real.parent != image_real:
            return None
        return model_real
    except (OSError, RuntimeError):
        return None


def _safe_model_file(cfg: Config, artifact: Artifact) -> Path | None:
    """Return a pinned regular file inside images/models, never following symlinks."""
    directory = _safe_model_directory(cfg)
    if directory is None or not artifact.name or Path(artifact.name).name != artifact.name:
        return None
    candidate = _file(cfg, artifact)
    try:
        info = candidate.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != artifact.size:
            return None
        resolved = candidate.resolve(strict=True)
        if resolved.parent != directory:
            return None
        return resolved
    except (OSError, RuntimeError):
        return None


def installed_models(cfg: Config) -> list[str]:
    """Models whose every pinned file is still a regular file in the managed model directory."""
    verified = set(_state(cfg).get("verified") or [])
    result = []
    for model in CATALOG:
        if model.id not in verified:
            continue
        if all(_safe_model_file(cfg, artifact) is not None for _, artifact in model.files):
            result.append(model.id)
    return result


def active_model(cfg: Config) -> str | None:
    chosen = _state(cfg).get("active")
    done = installed_models(cfg)
    if chosen in done:
        return chosen
    return done[-1] if done else None


def set_active(cfg: Config, model_id: str) -> None:
    get_model(model_id)
    if model_id not in installed_models(cfg):
        raise ImageGenError("Download that model first.")
    state = _state(cfg)
    state["active"] = model_id
    _write_state(cfg, state)


async def install_model(cfg: Config, model_id: str, profile: dict, *,
                        transport: httpx.AsyncBaseTransport | None = None,
                        force: bool = False) -> AsyncIterator[dict]:
    """Download and verify every file of one model; yields progress events."""
    model = get_model(model_id)
    if _safe_model_directory(cfg, create=True) is None:
        raise ImageGenError("The managed image-model directory is unsafe or cannot be created. Remove the symlink and retry.")
    cpu = not profile.get("vram_bytes")
    fit = rate(model, profile, cpu=cpu, installed=model_id in installed_models(cfg))
    if fit["rating"] == "too-big" and not force:
        raise ImageGenError(fit["reason"] or "This model does not fit this PC.")
    total = model.download_bytes
    done = 0
    async with egress.AsyncClient(transport=transport, timeout=httpx.Timeout(60, read=120)) as client:
        for index, (_, artifact) in enumerate(model.files, 1):
            label = f"File {index} of {len(model.files)}"
            try:
                async for event in downloads.download(client, artifact, _file(cfg, artifact)):
                    completed = done + int(event.get("completed") or 0)
                    yield {"type": "progress", "message": label, "completed": completed, "total": total}
            except LocalModelError:
                raise ImageGenError("A download could not be verified or the host is unreachable. "
                                    "Check your connection and free disk space, then retry: it resumes.") from None
            done += artifact.size
    state = _state(cfg)
    state["verified"] = sorted(set(state.get("verified") or []) | {model_id})
    state.setdefault("active", model_id)
    if state["active"] not in state["verified"]:
        state["active"] = model_id
    _write_state(cfg, state)
    yield {"type": "done", "model": model_id}


def remove_model(cfg: Config, model_id: str) -> None:
    """Delete one model's files, keeping any file another installed model shares."""
    model = get_model(model_id)
    state = _state(cfg)
    keep = {artifact.name for other in CATALOG if other.id != model_id and other.id in installed_models(cfg)
            for _, artifact in other.files}
    for _, artifact in model.files:
        if artifact.name not in keep:
            _file(cfg, artifact).unlink(missing_ok=True)
            _file(cfg, artifact).with_suffix(_file(cfg, artifact).suffix + ".part").unlink(missing_ok=True)
    state["verified"] = [item for item in state.get("verified") or [] if item != model_id]
    if state.get("active") == model_id:
        state.pop("active", None)
    _write_state(cfg, state)


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------

#: Pinned stable-diffusion.cpp release builds: key -> (archive name, size,
#: SHA-256). Filled by ``scripts/pin_sd_engine.py`` from GitHub's release
#: digests and reviewed like any other pin. Empty means there is no managed
#: build yet: Kova then uses ``[images] engine`` or ``sd-server`` on the PATH.
ENGINE_RELEASE = ""
ENGINE_BUILDS: dict[str, tuple[str, int, str]] = {}
ENGINE_NAMES = ("sd-server", "sd-server.exe")
ENGINE_HELP = ("Kova needs stable-diffusion.cpp's sd-server to draw. Download a release for your system "
               "from https://github.com/leejet/stable-diffusion.cpp/releases, then run: "
               "kova config set images.engine /path/to/sd-server")


def engine_key(*, cpu: bool) -> str | None:
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    system = {"Linux": "linux", "Windows": "win", "Darwin": "macos"}.get(platform.system())
    if not arch or not system:
        return None
    backend = "metal" if system == "macos" else ("cpu" if cpu else "vulkan")
    return f"{system}-{backend}-{arch}"


def engine_artifact(*, cpu: bool) -> Artifact | None:
    key = engine_key(cpu=cpu)
    if not ENGINE_RELEASE or key not in ENGINE_BUILDS:
        return None
    name, size, digest = ENGINE_BUILDS[key]
    url = f"https://github.com/leejet/stable-diffusion.cpp/releases/download/{ENGINE_RELEASE}/{name}"
    return Artifact(url, name, size, digest)


def _safe_engine_directory(cfg: Config, *, create: bool = False) -> Path | None:
    """Resolve the managed image-engine directory without following managed symlinks."""
    image_root = root(cfg)
    folder = image_root / "engine"
    try:
        if create:
            if image_root.exists() or image_root.is_symlink():
                if not stat.S_ISDIR(image_root.lstat().st_mode):
                    return None
            else:
                image_root.mkdir(parents=True, exist_ok=True)
            if folder.exists() or folder.is_symlink():
                if not stat.S_ISDIR(folder.lstat().st_mode):
                    return None
            else:
                folder.mkdir()
        image_info = image_root.lstat()
        engine_info = folder.lstat()
        if not stat.S_ISDIR(image_info.st_mode) or not stat.S_ISDIR(engine_info.st_mode):
            return None
        image_real = image_root.resolve(strict=True)
        engine_real = folder.resolve(strict=True)
        if engine_real.parent != image_real:
            return None
        return engine_real
    except (OSError, RuntimeError):
        return None


def _managed_binary(cfg: Config) -> Path | None:
    folder = _safe_engine_directory(cfg)
    if folder is None:
        return None
    # A completion marker is meaningful only when it matches an archive digest
    # pinned in this build. Never trust a marker or executable reached by symlink.
    trusted_digests = {record[2] for record in ENGINE_BUILDS.values()}
    if not trusted_digests:
        return None
    found: list[Path] = []
    try:
        for entry in folder.iterdir():
            if not entry.name.endswith(".d"):
                continue
            try:
                entry_info = entry.lstat()
                if not stat.S_ISDIR(entry_info.st_mode):
                    continue
                bundle = entry.resolve(strict=True)
                if bundle.parent != folder:
                    continue
                marker = bundle / ".complete"
                marker_info = marker.lstat()
                if not stat.S_ISREG(marker_info.st_mode):
                    continue
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(marker, flags)
                with os.fdopen(descriptor, "r", encoding="ascii") as handle:
                    opened_marker = os.fstat(handle.fileno())
                    if (not stat.S_ISREG(opened_marker.st_mode)
                            or (marker_info.st_dev, marker_info.st_ino)
                            != (opened_marker.st_dev, opened_marker.st_ino)):
                        continue
                    # The installer writes exactly 64 lowercase hex characters; do not
                    # normalize whitespace or accept appended data in a completion marker.
                    digest = handle.read(65)
                if digest not in trusted_digests:
                    continue
                for path in bundle.rglob("*"):
                    if path.name not in ENGINE_NAMES:
                        continue
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    resolved = path.resolve(strict=True)
                    if not resolved.is_relative_to(bundle):
                        continue
                    found.append(resolved)
            except (OSError, RuntimeError, UnicodeError):
                continue
    except (OSError, RuntimeError):
        return None
    return found[0] if len(found) == 1 else None


def find_engine(cfg: Config) -> tuple[Path | None, str]:
    """The sd-server to run and where it came from, or ``(None, reason)``."""
    if cfg.images_engine:
        path = Path(cfg.images_engine).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return path, "configured"
        return None, "The program in [images] engine is missing or not executable."
    managed = _managed_binary(cfg)
    if managed is not None:
        return managed, "managed"
    found = next((shutil.which(name) for name in ENGINE_NAMES if shutil.which(name)), None)
    if found:
        return Path(found), "path"
    return None, ENGINE_HELP


async def install_engine(cfg: Config, *, cpu: bool,
                         transport: httpx.AsyncBaseTransport | None = None) -> AsyncIterator[dict]:
    """Fetch the pinned sd-server build, when this Kova pins one for this system."""
    artifact = engine_artifact(cpu=cpu)
    if artifact is None:
        raise ImageGenError(ENGINE_HELP)
    folder = _safe_engine_directory(cfg, create=True)
    if folder is None:
        raise ImageGenError("The managed image-engine directory is unsafe or cannot be created. Remove the symlink and retry.")
    archive = folder / artifact.name
    destination = folder / (artifact.name + ".d")
    staging = folder / (artifact.name + ".unpack")
    async with egress.AsyncClient(transport=transport, timeout=httpx.Timeout(60, read=120)) as client:
        async for event in downloads.download(client, artifact, archive):
            yield {**event, "message": "Image engine"}
    try:
        if not (destination / ".complete").is_file():
            shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True)
            downloads._extract(archive, staging)
            (staging / ".complete").write_text(artifact.sha256)
            shutil.rmtree(destination, ignore_errors=True)
            staging.replace(destination)
        for path in destination.rglob("sd-server*"):
            if path.name in ENGINE_NAMES:
                path.chmod(0o700)
    except (OSError, ValueError) as exc:
        raise ImageGenError("The image engine could not be unpacked. Free some disk space and retry.") from exc
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@dataclass
class _Running:
    process: subprocess.Popen
    model: str
    url: str
    started: float = field(default_factory=time.monotonic)


class ImageEngine:
    """One sd-server owned by this Kova server, restarted to switch models."""

    def __init__(self, cfg: Config, *, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.transport = transport
        self.running: _Running | None = None
        self.lock = asyncio.Lock()
        self.busy = False

    def command(self, binary: Path, model: ImageModel, port: int) -> list[str]:
        argv = [str(binary)]
        for option, artifact in model.files:
            path = _safe_model_file(self.cfg, artifact)
            if path is None:
                raise ImageGenError("A model weight is missing or is not a regular file inside Kova's managed image-model directory. Reinstall the model.")
            argv += [option, str(path)]
        argv += ["--listen-ip", "127.0.0.1", "--listen-port", str(port),
                 "--steps", str(model.steps), "--cfg-scale", str(model.cfg_scale),
                 "-W", str(model.size), "-H", str(model.size), *model.extra_args]
        return argv

    async def _start(self, model: ImageModel) -> _Running:
        binary, reason = find_engine(self.cfg)
        if binary is None:
            raise ImageGenError(reason)
        port = _free_port()
        argv = self.command(binary, model, port)
        log = root(self.cfg) / "engine.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        flags = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
        with log.open("ab") as output:
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                       cwd=str(root(self.cfg)), **flags)
        url = f"http://127.0.0.1:{port}"
        running = _Running(process, model.id, url)
        deadline = time.monotonic() + START_TIMEOUT
        async with egress.AsyncClient(transport=self.transport, timeout=5) as client:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise ImageGenError("The image engine stopped while starting. Its log is images/engine.log "
                                        "in the Kova folder; the model may not fit in memory.")
                try:
                    response = await client.get(url + "/v1/models")
                    if response.status_code == 200 and response.json().get("data"):
                        return running
                except (httpx.HTTPError, ValueError):
                    pass
                await asyncio.sleep(0.5)
        _terminate(process)
        raise ImageGenError("The image engine took too long to start.")

    async def url_for(self, model_id: str) -> str:
        model = get_model(model_id)
        if self.running and self.running.model == model_id and self.running.process.poll() is None:
            return self.running.url
        self.stop()
        self.running = await self._start(model)
        return self.running.url

    def stop(self) -> None:
        if self.running is not None:
            _terminate(self.running.process)
            self.running = None

    def status(self) -> dict:
        alive = self.running is not None and self.running.process.poll() is None
        return {"running": alive, "model": self.running.model if alive else None, "busy": self.busy}


def _terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        parent = psutil.Process(process.pid)
        children = parent.children(recursive=True)
    except psutil.Error:
        children = []
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    for child in children:
        try:
            child.kill()
        except psutil.Error:
            pass


# ---------------------------------------------------------------------------
# Generating
# ---------------------------------------------------------------------------

def _clean_prompt(prompt: str) -> str:
    text = _EXTRA_TAG.sub("", str(prompt or "")).strip()
    if not text:
        raise ImageGenError("Describe the picture you want.")
    if len(text) > MAX_PROMPT:
        raise ImageGenError(f"Keep the description under {MAX_PROMPT} characters.")
    return text


def _slug(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.casefold())
    slug = "-".join(words)[:40].strip("-")
    return slug or "image"


def _png_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read and validate the PNG IHDR without decompressing image pixels."""
    if len(data) < 33 or not data.startswith(PNG_MAGIC):
        return None
    if int.from_bytes(data[8:12], "big") != 13 or data[12:16] != b"IHDR":
        return None
    ihdr = data[16:29]
    expected_crc = int.from_bytes(data[29:33], "big")
    if (zlib.crc32(data[12:29]) & 0xFFFFFFFF) != expected_crc:
        return None
    width = int.from_bytes(ihdr[0:4], "big")
    height = int.from_bytes(ihdr[4:8], "big")
    bit_depth, color_type, compression, filter_method, interlace = ihdr[8:13]
    valid_bit_depths = {
        0: {1, 2, 4, 8, 16},
        2: {8, 16},
        3: {1, 2, 4, 8},
        4: {8, 16},
        6: {8, 16},
    }
    if (width <= 0 or height <= 0
            or bit_depth not in valid_bit_depths.get(color_type, set())
            or compression != 0 or filter_method != 0 or interlace not in (0, 1)):
        return None
    if width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION:
        return None
    if width * height > MAX_IMAGE_PIXELS:
        return None
    return width, height


def _save(cfg: Config, data: bytes, meta: dict) -> dict:
    if len(data) > MAX_IMAGE_BYTES or _png_dimensions(data) is None:
        raise ImageGenError("The image server did not send back a valid PNG within the supported dimensions.")
    folder = _safe_output_dir(cfg, create=True)
    if folder is None:
        raise ImageGenError("The managed Images folder is unsafe or cannot be created. Remove the symlink and retry.")
    stem = datetime.now().strftime("%Y-%m-%d-%H%M%S") + "-" + _slug(meta["prompt"])
    token = secrets.token_hex(8)
    temporary = folder / f".{token}.png.part"
    metadata_temporary = folder / f".{token}.json.part"
    reservation = None
    try:
        with temporary.open("xb") as handle:
            handle.write(data)
        with metadata_temporary.open("x", encoding="utf-8") as handle:
            json.dump(meta, handle, indent=2)

        # Claim each candidate with exclusive creation. The reservation file
        # coordinates concurrent saves without requiring hard-link support on
        # the user's filesystem. Publish the completed PNG with one atomic
        # same-directory replace, so the gallery never sees a partial image.
        counter = 1
        while True:
            name = stem + (f"-{counter}" if counter > 1 else "") + ".png"
            picture = folder / name
            candidate_reservation = folder / f".{name}.reserve"
            try:
                with candidate_reservation.open("x", encoding="ascii"):
                    pass
            except FileExistsError:
                counter += 1
                continue
            except OSError:
                candidate_reservation.unlink(missing_ok=True)
                raise
            try:
                try:
                    picture.lstat()
                except FileNotFoundError:
                    pass
                else:
                    candidate_reservation.unlink(missing_ok=True)
                    counter += 1
                    continue
                reservation = candidate_reservation
                os.replace(temporary, picture)
                break
            except OSError:
                candidate_reservation.unlink(missing_ok=True)
                raise

        sidecar = folder / (name[:-4] + ".json")
        try:
            os.replace(metadata_temporary, sidecar)
        except OSError:
            picture.unlink(missing_ok=True)
            raise
    except OSError:
        raise ImageGenError("The picture could not be saved. Check the available disk space and try again.") from None
    finally:
        temporary.unlink(missing_ok=True)
        metadata_temporary.unlink(missing_ok=True)
        if reservation is not None:
            reservation.unlink(missing_ok=True)
    return {**meta, "name": name}


def parse_size(size: str | None, allowed: tuple[str, ...]) -> tuple[int, int]:
    chosen = size or allowed[0]
    if chosen not in allowed:
        raise ImageGenError("Choose one of these sizes: " + ", ".join(allowed) + ".")
    width, height = chosen.split("x")
    return int(width), int(height)


async def _read_image_response(response: httpx.Response) -> bytes:
    """Read one image response with a hard cap before JSON/base64 decoding."""
    if response.status_code != 200:
        raise ImageGenError(f"The image server answered HTTP {response.status_code}.")
    declared = response.headers.get("content-length")
    if declared is not None:
        try:
            declared_bytes = int(declared)
        except ValueError:
            raise ImageGenError("The image server sent an invalid response length.") from None
        if declared_bytes < 0 or declared_bytes > MAX_IMAGE_RESPONSE_BYTES:
            raise ImageGenError("The image server response is too large.")

    payload = bytearray()
    async for chunk in response.aiter_bytes():
        if len(payload) + len(chunk) > MAX_IMAGE_RESPONSE_BYTES:
            raise ImageGenError("The image server response is too large.")
        payload.extend(chunk)
    try:
        body = json.loads(payload)
        items = body.get("data") if isinstance(body, dict) else None
        encoded = items[0].get("b64_json") if items and isinstance(items[0], dict) else None
        if not isinstance(encoded, str):
            raise ImageGenError("The image server sent no picture (it must answer with b64_json).")
        if len(encoded) > ((MAX_IMAGE_BYTES + 2) // 3) * 4:
            raise ImageGenError("The image server did not send a PNG picture.")
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise ImageGenError("The image server sent an invalid image response.") from None
    if len(data) > MAX_IMAGE_BYTES or not data.startswith(PNG_MAGIC):
        raise ImageGenError("The image server did not send a PNG picture.")
    return data


@dataclass(frozen=True)
class ImageBackendCapabilities:
    """Features a selected image backend can truthfully provide."""

    id: str
    label: str
    remote: bool
    uses_local_model: bool
    seed: bool
    steps: bool
    negative_prompt: bool
    image_editing: bool
    progress: bool
    cancellation: bool

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "remote": self.remote,
            "uses_local_model": self.uses_local_model,
            "capabilities": {
                "seed": self.seed,
                "steps": self.steps,
                "negative_prompt": self.negative_prompt,
                "image_editing": self.image_editing,
                "progress": self.progress,
                "cancellation": self.cancellation,
            },
        }


@dataclass(frozen=True)
class ImageGenerationRequest:
    """Provider-neutral generation or edit request."""

    prompt: str
    size: str | None = None
    seed: int | None = None
    steps: int | None = None
    negative_prompt: str | None = None
    operation: Literal["generate", "edit"] = "generate"
    source_image: bytes | None = None
    markup_image: bytes | None = None
    request_id: str | None = None


@dataclass(frozen=True)
class ImageGenerationResult:
    """A validated image plus provider-neutral metadata for the gallery."""

    data: bytes
    model: str
    width: int
    height: int
    seed: int | None
    steps: int | None


ImageProgressCallback = Callable[[dict], Awaitable[None] | None]


class ImageBackend(Protocol):
    """Contract implemented by local, configured and future plugin backends."""

    @property
    def capabilities(self) -> ImageBackendCapabilities: ...

    async def generate(self, request: ImageGenerationRequest, *,
                       on_progress: ImageProgressCallback | None = None) -> ImageGenerationResult: ...

    async def edit(self, request: ImageGenerationRequest, *,
                   on_progress: ImageProgressCallback | None = None) -> ImageGenerationResult: ...

    async def cancel(self, request_id: str) -> bool: ...


async def _request_png(engine: ImageEngine, url: str, prompt: str,
                       width: int, height: int) -> bytes:
    """Run the common bounded OpenAI-compatible image request for either adapter."""
    async with egress.AsyncClient(
            transport=engine.transport,
            timeout=httpx.Timeout(GENERATE_TIMEOUT, connect=10)) as client:
        async with client.stream("POST", url + "/v1/images/generations", json={
                "prompt": prompt, "n": 1, "size": f"{width}x{height}",
                "output_format": "png"}) as response:
            return await _read_image_response(response)


class LocalStableDiffusionBackend:
    """Adapter for Kova-managed stable-diffusion.cpp or an explicitly selected local binary."""

    def __init__(self, cfg: Config, engine: ImageEngine):
        self.cfg = cfg
        self.engine = engine

    @property
    def capabilities(self) -> ImageBackendCapabilities:
        return ImageBackendCapabilities(
            id="stable-diffusion.cpp",
            label="Local stable-diffusion.cpp",
            remote=False,
            uses_local_model=True,
            seed=True,
            steps=True,
            negative_prompt=True,
            image_editing=False,
            progress=False,
            cancellation=False,
        )

    async def generate(self, request: ImageGenerationRequest, *,
                       on_progress: ImageProgressCallback | None = None) -> ImageGenerationResult:
        if request.operation != "generate":
            raise ImageGenError("The local image backend does not support image editing.")
        if request.source_image is not None:
            raise ImageGenError("The local image backend does not accept a reference image yet.")
        if on_progress is not None:
            raise ImageGenError("The local image backend does not report generation progress yet.")
        seed = request.seed if request.seed is not None else secrets.randbelow(2 ** 31)
        if not 0 <= int(seed) < 2 ** 31:
            raise ImageGenError("The seed must be a whole number from 0 to 2147483647.")
        model_id = active_model(self.cfg)
        if model_id is None:
            raise ImageGenError("Download an image model first: open Images and pick one.")
        model = get_model(model_id)
        width, height = parse_size(request.size or f"{model.size}x{model.size}", model.sizes)
        if request.steps is not None and not 1 <= int(request.steps) <= 60:
            raise ImageGenError("Steps must be from 1 to 60.")
        extras: dict = {"seed": int(seed)}
        if request.steps is not None:
            extras["sample_params"] = {"sample_steps": int(request.steps)}
        if request.negative_prompt:
            extras["negative_prompt"] = request.negative_prompt
        prompt = f"{request.prompt}<sd_cpp_extra_args>{json.dumps(extras)}</sd_cpp_extra_args>"
        url = await self.engine.url_for(model_id)
        data = await _request_png(self.engine, url, prompt, width, height)
        return ImageGenerationResult(
            data=data, model=model_id, width=width, height=height,
            seed=int(seed), steps=int(request.steps) if request.steps is not None else None,
        )

    async def edit(self, request: ImageGenerationRequest, *,
                   on_progress: ImageProgressCallback | None = None) -> ImageGenerationResult:
        raise ImageGenError("The local image backend does not support image editing yet.")

    async def cancel(self, request_id: str) -> bool:
        # Killing sd-server would affect later turns; do not pretend this is a
        # per-request cancellation API. The caller can still cancel its task.
        return False


class OpenAICompatibleImageBackend:
    """Adapter for the user-configured OpenAI-compatible image server."""

    def __init__(self, url: str, engine: ImageEngine, *, edit_model: str = "", editing_enabled: bool = False):
        self.url = url
        self.engine = engine
        self.edit_model = edit_model if edit_model in EDIT_MODELS else ""
        self.editing_enabled = bool(editing_enabled and self.edit_model)

    @property
    def capabilities(self) -> ImageBackendCapabilities:
        return ImageBackendCapabilities(
            id="openai-compatible",
            label="Configured image server",
            remote=not is_loopback_url(self.url),
            uses_local_model=False,
            seed=False,
            steps=False,
            negative_prompt=False,
            image_editing=self.editing_enabled,
            progress=False,
            cancellation=False,
        )

    async def generate(self, request: ImageGenerationRequest, *,
                       on_progress: ImageProgressCallback | None = None) -> ImageGenerationResult:
        if request.operation != "generate":
            raise ImageGenError("The configured image server adapter does not support image editing.")
        if request.source_image is not None:
            raise ImageGenError("The configured image server adapter does not accept a reference image.")
        if request.seed is not None or request.steps is not None or request.negative_prompt:
            raise ImageGenError(
                "Seed, steps, and negative prompts are only supported by the local image engine. "
                "Omit those options or switch back to local generation."
            )
        if on_progress is not None:
            raise ImageGenError("The configured image server adapter does not report generation progress.")
        width, height = parse_size(request.size, _SQUARE_LARGE + _SQUARE_SMALL)
        data = await _request_png(self.engine, self.url, request.prompt, width, height)
        return ImageGenerationResult(
            data=data, model="server", width=width, height=height, seed=None, steps=None,
        )

    async def edit(self, request: ImageGenerationRequest, *,
                   on_progress: ImageProgressCallback | None = None) -> ImageGenerationResult:
        if not self.editing_enabled:
            raise ImageGenError("Enable markup-guided editing for this configured image server in Images settings first.")
        if request.operation != "edit" or request.source_image is None or request.markup_image is None:
            raise ImageGenError("An original image and a transparent markup PNG are required for an edit.")
        if on_progress is not None:
            raise ImageGenError("The configured image edit endpoint does not report progress.")
        original_size = _png_dimensions(request.source_image)
        markup_size = _png_dimensions(request.markup_image)
        if original_size is None or markup_size is None:
            raise ImageGenError("The original and markup must both be valid PNG images.")
        if original_size != markup_size:
            raise ImageGenError("The transparent markup must have exactly the same dimensions as the original image.")
        if original_size[0] * original_size[1] > MAX_EDIT_PIXELS:
            raise ImageGenError("Image edits are limited to 16.7 megapixels by the selected backend.")
        if request.markup_image[25] not in (4, 6):
            raise ImageGenError("The markup must be a transparent PNG with an alpha channel.")
        if len(request.source_image) > MAX_IMAGE_BYTES or len(request.markup_image) > MAX_IMAGE_BYTES:
            raise ImageGenError("The original or markup image is too large.")
        async with egress.AsyncClient(
                transport=self.engine.transport,
                timeout=httpx.Timeout(GENERATE_TIMEOUT, connect=10)) as client:
            files = {
                "image": ("original.png", request.source_image, "image/png"),
                "markup": ("markup.png", request.markup_image, "image/png"),
            }
            data = {
                "model": self.edit_model,
                "prompt": request.prompt,
                "quality": "medium",
                "size": "auto",
                "output_format": "png",
            }
            async with client.stream("POST", self.url + "/v1/images/edits",
                                     data=data, files=files) as response:
                result_data = await _read_image_response(response)
        dimensions = _png_dimensions(result_data)
        if dimensions is None:
            raise ImageGenError("The image edit server returned an invalid PNG.")
        return ImageGenerationResult(
            data=result_data, model=self.edit_model, width=dimensions[0],
            height=dimensions[1], seed=None, steps=None,
        )

    async def cancel(self, request_id: str) -> bool:
        # The OpenAI-compatible generation endpoint does not expose a verified
        # cancellation route; closing the client stream is not proof the server
        # stopped its work.
        return False


def select_backend(cfg: Config, engine: ImageEngine) -> ImageBackend:
    """Select the configured backend without probing or changing any destination."""
    url = cfg.images_server.strip().rstrip("/")
    if url:
        return OpenAICompatibleImageBackend(url, engine, edit_model=cfg.images_edit_model, editing_enabled=cfg.images_editing)
    return LocalStableDiffusionBackend(cfg, engine)


def backend_info(cfg: Config, engine: ImageEngine) -> dict:
    """Return the active backend's explicit capability contract for clients."""
    return {
        **select_backend(cfg, engine).capabilities.as_dict(),
        "editing_enabled": bool(cfg.images_editing),
        "edit_model": cfg.images_edit_model,
    }


async def generate(cfg: Config, engine: ImageEngine, prompt: str, *, size: str | None = None,
                   seed: int | None = None, steps: int | None = None,
                   negative: str | None = None) -> dict:
    """Draw one picture with the selected backend and save its provider-neutral result."""
    text = _clean_prompt(prompt)
    negative_text = _EXTRA_TAG.sub("", negative or "").strip()
    if len(negative_text) > MAX_PROMPT:
        raise ImageGenError(f"Keep the negative prompt under {MAX_PROMPT} characters.")
    request = ImageGenerationRequest(
        prompt=text, size=size, seed=seed, steps=steps,
        negative_prompt=negative_text or None,
    )
    backend = select_backend(cfg, engine)
    if engine.busy:
        raise ImageGenError("Kova is already drawing a picture. Wait for it to finish.")
    async with engine.lock:
        engine.busy = True
        started = time.monotonic()
        try:
            result = await backend.generate(request)
        except egress.LocalOnlyError as exc:
            raise ImageGenError(str(exc)) from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, ImageGenError):
                raise
            raise ImageGenError("The image engine did not answer. Try again; a first picture can take a while.") from None
        finally:
            engine.busy = False
    meta = {"prompt": text, "negative": negative_text or None, "model": result.model,
            "width": result.width, "height": result.height, "seed": result.seed,
            "steps": result.steps,
            "seconds": round(time.monotonic() - started, 1),
            "created": datetime.now().astimezone().isoformat(timespec="seconds")}
    return await asyncio.to_thread(_save, cfg, result.data, meta)


async def edit(cfg: Config, engine: ImageEngine, prompt: str, *, source_name: str,
               markup: bytes) -> dict:
    """Apply a markup-guided edit and save a new image without changing its source."""
    text = _clean_prompt(prompt)
    original = await asyncio.to_thread(read_image, cfg, source_name)
    if original is None:
        raise ImageGenError("The original image is no longer available in the local gallery.")
    original_size = _png_dimensions(original)
    markup_size = _png_dimensions(markup)
    if original_size is None or markup_size is None:
        raise ImageGenError("The original and markup must both be valid PNG images.")
    if original_size != markup_size:
        raise ImageGenError("The transparent markup must have exactly the same dimensions as the original image.")
    if original_size[0] * original_size[1] > MAX_EDIT_PIXELS:
        raise ImageGenError("Image edits are limited to 16.7 megapixels.")
    if len(markup) > MAX_IMAGE_BYTES or markup[25] not in (4, 6):
        raise ImageGenError("The markup must be a bounded transparent PNG with an alpha channel.")
    backend = select_backend(cfg, engine)
    if not backend.capabilities.image_editing:
        raise ImageGenError("The selected image backend does not support markup-guided editing. Enable a supported edit model in Images settings.")
    if engine.busy:
        raise ImageGenError("Kova is already drawing or editing a picture. Wait for it to finish.")
    request = ImageGenerationRequest(
        prompt=text, operation="edit", source_image=original, markup_image=markup,
    )
    async with engine.lock:
        engine.busy = True
        started = time.monotonic()
        try:
            result = await backend.edit(request)
        except egress.LocalOnlyError as exc:
            raise ImageGenError(str(exc)) from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, ImageGenError):
                raise
            raise ImageGenError("The image edit server did not answer. Check the configured endpoint and try again.") from None
        finally:
            engine.busy = False
    meta = {
        "prompt": text,
        "negative": None,
        "model": result.model,
        "width": result.width,
        "height": result.height,
        "seed": result.seed,
        "steps": result.steps,
        "seconds": round(time.monotonic() - started, 1),
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "operation": "edit",
        "parent": source_name,
    }
    return await asyncio.to_thread(_save, cfg, result.data, meta)


# ---------------------------------------------------------------------------
# Gallery
# ---------------------------------------------------------------------------

def image_path(cfg: Config, name: str) -> Path | None:
    """A saved picture by name, confined to the Images folder; ``None`` otherwise."""
    if not _NAME.match(name or ""):
        return None
    folder = _safe_output_dir(cfg)
    if folder is None:
        return None
    path = folder / name
    if path.is_symlink() or not path.is_file():
        return None
    return path

def read_image(cfg: Config, name: str) -> bytes | None:
    """Read one bounded gallery PNG without following symlinks or racing replacement."""
    path = image_path(cfg, name)
    if path is None:
        return None
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_IMAGE_BYTES:
            return None
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if (not stat.S_ISREG(opened.st_mode)
                    or (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino)):
                return None
            data = handle.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES or _png_dimensions(data) is None:
            return None
        return data
    except OSError:
        return None



def _read_gallery_metadata(path: Path) -> dict:
    """Read a regular sidecar without following symlinks or racing a replacement."""
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            return {}
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            opened = os.fstat(handle.fileno())
            if (not stat.S_ISREG(opened.st_mode)
                    or (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino)):
                return {}
            loaded = json.load(handle)
        if not isinstance(loaded, dict):
            return {}
        return {key: loaded.get(key) for key in
                ("prompt", "negative", "model", "width", "height", "seed", "steps", "seconds", "created", "operation", "parent")}
    except (OSError, ValueError, TypeError):
        return {}


def gallery(cfg: Config, *, limit: int = 200) -> list[dict]:
    folder = _safe_output_dir(cfg)
    if folder is None:
        return []
    rows = []
    for path in sorted(folder.glob("*.png"), key=lambda item: item.name, reverse=True)[:limit]:
        if not _NAME.match(path.name) or path.is_symlink():
            continue
        meta = _read_gallery_metadata(folder / (path.name[:-4] + ".json"))
        rows.append({"name": path.name, **meta})
    return rows


def delete_image(cfg: Config, name: str) -> bool:
    path = image_path(cfg, name)
    if path is None:
        return False
    path.unlink()
    (path.parent / (name[:-4] + ".json")).unlink(missing_ok=True)
    return True
