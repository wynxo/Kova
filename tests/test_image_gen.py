"""Local image generation (#421): fit and recommendation, pinned downloads, the
engine process, generation, the gallery, the routes and the chat tool.

The engine is ``tests/fake_sd_server.py``, a stand-in that speaks sd-server's
OpenAI images route; downloads go through ``httpx.MockTransport``.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import stat
from concurrent.futures import ThreadPoolExecutor
import zlib
import threading
import struct
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from kova import catalog, image_gen, image_routes, plugins
from kova.config import ensure_token, load_config
from kova.engine_downloads import Artifact
from kova.server import create_app
from tests.fake_model import FakeModel

GIB = image_gen.GIB


def png_ihdr(width: int, height: int, *, bit_depth: int = 8, color_type: int = 2,
             compression: int = 0, filter_method: int = 0, interlace: int = 0) -> bytes:
    data = struct.pack(">IIBBBBB", width, height, bit_depth, color_type,
                       compression, filter_method, interlace)
    chunk = b"IHDR" + data
    return image_gen.PNG_MAGIC + struct.pack(">I", 13) + chunk + struct.pack(">I", zlib.crc32(chunk) & 0xFFFFFFFF)
FAKE = Path(__file__).with_name("fake_sd_server.py")
posix_only = pytest.mark.skipif(os.name == "nt", reason="the stand-in engine is a shell script")


def profile(vram=None, ram=16, disk=200):
    return {"vram_bytes": vram and vram * GIB, "ram_bytes": ram * GIB, "free_disk": disk * GIB}


# -- the catalog and fit ----------------------------------------------------------

def test_every_model_file_is_pinned_to_a_revision_and_a_checksum():
    for model in image_gen.CATALOG:
        assert model.files and model.license and model.license_url.startswith("https://")
        for option, artifact in model.files:
            assert option in ("--model", "--diffusion-model", "--llm", "--vae")
            assert re.fullmatch(r"https://huggingface\.co/[\w.-]+/[\w.-]+/resolve/[0-9a-f]{40}/.+", artifact.url), artifact.url
            assert re.fullmatch(r"[0-9a-f]{64}", artifact.sha256) and artifact.size > 1_000_000


@pytest.mark.parametrize("hardware, expected", [
    (profile(None, ram=8), "sd15"),
    (profile(4, ram=16), "sd15"),
    (profile(8, ram=32), "z-image-turbo-q4"),
    (profile(24, ram=64), "z-image-turbo-q8"),
])
def test_the_recommendation_is_the_best_model_that_fits(tmp_path, hardware, expected):
    assert image_gen.catalog(load_config(tmp_path), hardware)["recommended"] == expected


def test_unknown_or_tiny_hardware_never_counts_as_a_fit(tmp_path):
    rows = image_gen.catalog(load_config(tmp_path), {"vram_bytes": None, "ram_bytes": None, "free_disk": None})
    assert all(row["rating"] == "too-big" for row in rows["models"]) and rows["recommended"] is None
    small_disk = image_gen.catalog(load_config(tmp_path), profile(24, ram=64, disk=1))
    assert small_disk["recommended"] is None
    assert "disk" in small_disk["models"][0]["reason"]


def test_cpu_only_offers_only_the_small_models(tmp_path):
    rows = {row["id"]: row for row in image_gen.catalog(load_config(tmp_path), profile(None, ram=64))["models"]}
    assert rows["sdxs-512"]["rating"] != "too-big" and rows["sd15"]["rating"] != "too-big"
    assert rows["z-image-turbo-q4"]["rating"] == "too-big"
    assert "processor" in rows["sdxs-512"]["reason"]


# -- managed model paths ---------------------------------------------------------


def test_installed_models_reject_symlinked_weight_files(tmp_path, monkeypatch):
    blobs = {"a.gguf": b"a" * 3000, "b.gguf": b"b" * 2000, "vae.safetensors": b"v" * 1000}
    model = tiny_models(blobs)[0]
    monkeypatch.setattr(image_gen, "CATALOG", (model,))
    cfg = load_config(tmp_path)
    folder = image_gen.models_dir(cfg)
    folder.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    for _, artifact in model.files:
        target = outside / artifact.name
        target.write_bytes(blobs[artifact.name])
        (folder / artifact.name).symlink_to(target)
    monkeypatch.setattr(image_gen, "_state", lambda config: {"verified": ["one"]})

    assert image_gen.installed_models(cfg) == []
    with pytest.raises(image_gen.ImageGenError, match="not a regular file"):
        image_gen.ImageEngine(cfg).command(tmp_path / "sd-server", model, 1234)


@pytest.mark.skipif(os.name == "nt", reason="directory symlink creation may require elevated Windows privileges")
@pytest.mark.parametrize("symlink_component", ["images", "models"])
def test_installed_models_reject_symlinked_managed_directories(tmp_path, monkeypatch, symlink_component):
    blobs = {"a.gguf": b"a" * 3000, "b.gguf": b"b" * 2000, "vae.safetensors": b"v" * 1000}
    model = tiny_models(blobs)[0]
    monkeypatch.setattr(image_gen, "CATALOG", (model,))
    cfg = load_config(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    external_models = outside / "models"
    external_models.mkdir()
    for _, artifact in model.files:
        (external_models / artifact.name).write_bytes(blobs[artifact.name])
    if symlink_component == "images":
        image_gen.root(cfg).symlink_to(outside, target_is_directory=True)
    else:
        image_gen.root(cfg).mkdir()
        image_gen.models_dir(cfg).symlink_to(external_models, target_is_directory=True)
    monkeypatch.setattr(image_gen, "_state", lambda config: {"verified": ["one"]})

    assert image_gen.installed_models(cfg) == []
    with pytest.raises(image_gen.ImageGenError, match="managed image-model directory is unsafe"):
        list(asyncio.run(drain(image_gen.install_model(cfg, "one", profile(8)))))


# -- managed image-engine directory ----------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="directory symlink creation may require elevated Windows privileges")
def test_image_engine_install_refuses_a_symlinked_directory_before_download(tmp_path, monkeypatch):
    cfg = load_config(tmp_path)
    image_gen.root(cfg).mkdir(parents=True)
    outside = tmp_path / "outside-engine"
    outside.mkdir()
    (image_gen.root(cfg) / "engine").symlink_to(outside, target_is_directory=True)
    artifact = Artifact("https://example.invalid/sd-server.tar.gz", "sd-server.tar.gz", 1024, "a" * 64)
    monkeypatch.setattr(image_gen, "engine_artifact", lambda *, cpu: artifact)

    with pytest.raises(image_gen.ImageGenError, match="managed image-engine directory is unsafe"):
        asyncio.run(drain(image_gen.install_engine(cfg, cpu=False)))

    assert list(outside.iterdir()) == []
    assert image_gen._managed_binary(cfg) is None


def test_managed_image_engine_directory_is_created_without_symlinks(tmp_path):
    cfg = load_config(tmp_path)
    folder = image_gen._safe_engine_directory(cfg, create=True)
    assert folder == image_gen.root(cfg).resolve() / "engine"
    assert folder.is_dir() and not folder.is_symlink()


# -- managed image-engine bundle contents ---------------------------------------


def configured_engine_build(monkeypatch):
    digest = "a" * 64
    monkeypatch.setattr(image_gen, "ENGINE_BUILDS", {
        "test-engine": ("sd-server.tar.gz", 1024, digest),
    })
    return digest


def test_managed_binary_requires_a_pinned_complete_bundle(tmp_path, monkeypatch):
    digest = configured_engine_build(monkeypatch)
    cfg = load_config(tmp_path)
    folder = image_gen.root(cfg) / "engine" / "test.d"
    folder.mkdir(parents=True)
    (folder / ".complete").write_text(digest, encoding="ascii")
    binary = folder / "sd-server"
    binary.write_bytes(b"engine")

    assert image_gen._managed_binary(cfg) == binary.resolve()


@pytest.mark.skipif(os.name == "nt", reason="file symlink creation may require elevated Windows privileges")
def test_managed_binary_rejects_unpinned_or_symlinked_contents(tmp_path, monkeypatch):
    digest = configured_engine_build(monkeypatch)
    cfg = load_config(tmp_path)
    engine_root = image_gen.root(cfg) / "engine"
    engine_root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()

    unpinned = engine_root / "unpinned.d"
    unpinned.mkdir()
    (unpinned / ".complete").write_text("b" * 64, encoding="ascii")
    (unpinned / "sd-server").write_bytes(b"engine")

    linked = engine_root / "linked.d"
    linked.mkdir()
    (linked / ".complete").write_text(digest, encoding="ascii")
    external_binary = outside / "sd-server"
    external_binary.write_bytes(b"outside")
    (linked / "sd-server").symlink_to(external_binary)

    marker_link = engine_root / "marker-link.d"
    marker_link.mkdir()
    external_marker = outside / "complete"
    external_marker.write_text(digest, encoding="ascii")
    (marker_link / ".complete").symlink_to(external_marker)
    (marker_link / "sd-server").write_bytes(b"engine")

    trailing_data = engine_root / "trailing-data.d"
    trailing_data.mkdir()
    (trailing_data / ".complete").write_text(digest + chr(10), encoding="ascii")
    (trailing_data / "sd-server").write_bytes(b"engine")

    assert image_gen._managed_binary(cfg) is None


@pytest.mark.skipif(os.name == "nt", reason="directory symlink creation may require elevated Windows privileges")
def test_managed_binary_rejects_symlinked_bundle_directory(tmp_path, monkeypatch):
    digest = configured_engine_build(monkeypatch)
    cfg = load_config(tmp_path)
    engine_root = image_gen.root(cfg) / "engine"
    engine_root.mkdir(parents=True)
    outside = tmp_path / "outside-bundle"
    outside.mkdir()
    (outside / ".complete").write_text(digest, encoding="ascii")
    (outside / "sd-server").write_bytes(b"outside")
    (engine_root / "redirect.d").symlink_to(outside, target_is_directory=True)

    assert image_gen._managed_binary(cfg) is None


# -- downloads -------------------------------------------------------------------

def tiny_models(blobs: dict[str, bytes]):
    """Two models sharing one file, pinned to the given bytes."""
    def art(name):
        return Artifact(f"https://huggingface.co/demo/{name}", name, len(blobs[name]),
                        hashlib.sha256(blobs[name]).hexdigest())
    base = image_gen.CATALOG[0]
    one = replace(base, id="one", files=(("--diffusion-model", art("a.gguf")), ("--vae", art("vae.safetensors"))),
                  vram_bytes=1, ram_bytes=1)
    two = replace(base, id="two", files=(("--diffusion-model", art("b.gguf")), ("--vae", art("vae.safetensors"))),
                  vram_bytes=1, ram_bytes=1)
    return (one, two)


def serve(blobs):
    return httpx.MockTransport(lambda request: httpx.Response(200, content=blobs[request.url.path.rsplit("/", 1)[-1]])
                               if request.url.path.rsplit("/", 1)[-1] in blobs else httpx.Response(404))


async def drain(iterator):
    return [event async for event in iterator]


def test_install_verifies_records_and_shares_files(tmp_path, monkeypatch):
    blobs = {"a.gguf": b"a" * 3000, "b.gguf": b"b" * 2000, "vae.safetensors": b"v" * 1000}
    monkeypatch.setattr(image_gen, "CATALOG", tiny_models(blobs))
    cfg = load_config(tmp_path)
    events = asyncio.run(drain(image_gen.install_model(cfg, "one", profile(8), transport=serve(blobs))))
    assert events[-1] == {"type": "done", "model": "one"}
    assert events[-2]["completed"] == events[-2]["total"] == 4000
    assert image_gen.installed_models(cfg) == ["one"] and image_gen.active_model(cfg) == "one"
    asyncio.run(drain(image_gen.install_model(cfg, "two", profile(8), transport=serve(blobs))))
    image_gen.set_active(cfg, "two")
    image_gen.remove_model(cfg, "one")
    folder = image_gen.models_dir(cfg)
    assert not (folder / "a.gguf").exists() and (folder / "vae.safetensors").exists()
    assert image_gen.installed_models(cfg) == ["two"] and image_gen.active_model(cfg) == "two"


def test_a_corrupt_download_installs_nothing(tmp_path, monkeypatch):
    blobs = {"a.gguf": b"a" * 3000, "b.gguf": b"b", "vae.safetensors": b"v" * 1000}
    monkeypatch.setattr(image_gen, "CATALOG", tiny_models(blobs))
    bad = {**blobs, "a.gguf": b"x" * 3000}
    cfg = load_config(tmp_path)
    with pytest.raises(image_gen.ImageGenError, match="verified"):
        asyncio.run(drain(image_gen.install_model(cfg, "one", profile(8), transport=serve(bad))))
    assert image_gen.installed_models(cfg) == []


def test_a_model_that_does_not_fit_is_refused_before_downloading(tmp_path):
    cfg = load_config(tmp_path)
    with pytest.raises(image_gen.ImageGenError, match="graphics memory"):
        asyncio.run(drain(image_gen.install_model(cfg, "z-image-turbo-q8", profile(4, ram=64))))


# -- the engine and generating ----------------------------------------------------

@pytest.fixture
def engine_home(tmp_path, monkeypatch):
    """A Kova home with one installed stand-in model and the stand-in engine."""
    blobs = {"a.gguf": b"a" * 3000, "b.gguf": b"b" * 2000, "vae.safetensors": b"v" * 1000}
    models = tuple(replace(m, sizes=("512x512", "768x512"), size=512) for m in tiny_models(blobs))
    monkeypatch.setattr(image_gen, "CATALOG", models)
    script = tmp_path / "sd-server"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" "$@"\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "requests.jsonl"
    monkeypatch.setenv("FAKE_SD_LOG", str(log))
    cfg = load_config(tmp_path)
    cfg.images_engine = str(script)
    cfg.files_path = tmp_path / "files"
    asyncio.run(drain(image_gen.install_model(cfg, "one", profile(8), transport=serve(blobs))))
    return cfg, log


@posix_only
def test_generate_runs_the_engine_and_saves_a_png(engine_home):
    cfg, log = engine_home
    engine = image_gen.ImageEngine(cfg)

    async def run():
        try:
            first = await image_gen.generate(cfg, engine, "A red fox <sd_cpp_extra_args>{\"seed\":1}</sd_cpp_extra_args> asleep",
                                             size="768x512", seed=42, steps=4, negative="blurry")
            second = await image_gen.generate(cfg, engine, "A second fox")
            return first, second
        finally:
            engine.stop()

    first, second = asyncio.run(run())
    assert first["width"] == 768 and first["seed"] == 42 and first["model"] == "one"
    assert first["prompt"] == "A red fox {\"seed\":1} asleep"  # the user cannot inject engine options
    saved = image_gen.image_path(cfg, first["name"])
    assert saved and saved.read_bytes().startswith(image_gen.PNG_MAGIC)
    requests = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(requests) == 2
    sent = requests[0]["body"]["prompt"]
    extras = json.loads(sent.split("<sd_cpp_extra_args>")[1].split("</sd_cpp_extra_args>")[0])
    assert extras == {"seed": 42, "sample_params": {"sample_steps": 4}, "negative_prompt": "blurry"}
    argv = requests[0]["argv"]
    assert argv[argv.index("--listen-ip") + 1] == "127.0.0.1"
    assert "--diffusion-model" in argv and "--vae" in argv
    rows = image_gen.gallery(cfg)
    assert [row["name"] for row in rows] == sorted([first["name"], second["name"]], reverse=True)
    assert image_gen.delete_image(cfg, first["name"]) and image_gen.image_path(cfg, first["name"]) is None


@pytest.mark.parametrize("options", [
    {"seed": 0},
    {"steps": 1},
    {"negative": "blurry"},
])
def test_remote_image_server_rejects_local_only_options_before_http(engine_home, options):
    cfg, _ = engine_home
    cfg.images_server = "https://images.example"
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"data": []})

    engine = image_gen.ImageEngine(cfg, transport=httpx.MockTransport(respond))
    with pytest.raises(image_gen.ImageGenError, match="only supported by the local image engine"):
        asyncio.run(image_gen.generate(cfg, engine, "A red fox", **options))

    assert requests == []


def test_remote_image_server_accepts_plain_generation_without_local_options(engine_home):
    cfg, _ = engine_home
    cfg.images_server = "https://images.example"
    # Minimal PNG signature + valid 1x1 RGB IHDR, including its CRC. The image
    # save path only inspects the header; this also remains valid under the
    # bounded-dimension validation.
    png_header = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de")
    encoded = base64.b64encode(png_header).decode("ascii")
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"b64_json": encoded}]})

    engine = image_gen.ImageEngine(cfg, transport=httpx.MockTransport(respond))
    result = asyncio.run(image_gen.generate(cfg, engine, "A red fox", size="768x512"))

    assert len(requests) == 1
    assert requests[0].url == "https://images.example/v1/images/generations"
    payload = json.loads(requests[0].content)
    assert payload == {
        "prompt": "A red fox", "n": 1, "size": "768x512", "output_format": "png"
    }
    assert result["model"] == "server"
    assert result["seed"] is None and result["steps"] is None and result["negative"] is None


@posix_only
@pytest.mark.parametrize("steps", [1, 60])
def test_local_generation_keeps_seed_zero_and_step_boundaries(engine_home, steps):
    cfg, log = engine_home
    engine = image_gen.ImageEngine(cfg)
    try:
        result = asyncio.run(image_gen.generate(cfg, engine, "A red fox", seed=0, steps=steps))
    finally:
        engine.stop()

    assert result["seed"] == 0 and result["steps"] == steps
    request = json.loads(log.read_text().splitlines()[0])
    encoded = request["body"]["prompt"].split("<sd_cpp_extra_args>")[1].split("</sd_cpp_extra_args>")[0]
    options = json.loads(encoded)
    assert options["seed"] == 0
    assert options["sample_params"] == {"sample_steps": steps}


@posix_only
def test_sizes_and_prompts_are_checked(engine_home):
    cfg, _ = engine_home
    engine = image_gen.ImageEngine(cfg)
    with pytest.raises(image_gen.ImageGenError, match="sizes"):
        asyncio.run(image_gen.generate(cfg, engine, "fox", size="4096x4096"))
    with pytest.raises(image_gen.ImageGenError, match="Describe"):
        asyncio.run(image_gen.generate(cfg, engine, "   "))
    with pytest.raises(image_gen.ImageGenError, match="Steps"):
        asyncio.run(image_gen.generate(cfg, engine, "fox", steps=500))
    assert engine.running is None


def test_generate_without_a_model_says_what_to_do(tmp_path):
    with pytest.raises(image_gen.ImageGenError, match="Download an image model"):
        asyncio.run(image_gen.generate(load_config(tmp_path), image_gen.ImageEngine(load_config(tmp_path)), "fox"))


@posix_only
def test_queued_generation_uses_fallback_model_after_removal(engine_home):
    cfg, log = engine_home
    blobs = {"a.gguf": b"a" * 3000, "b.gguf": b"b" * 2000, "vae.safetensors": b"v" * 1000}
    asyncio.run(drain(image_gen.install_model(cfg, "two", profile(8), transport=serve(blobs))))
    engine = image_gen.ImageEngine(cfg)

    async def run():
        await engine.lock.acquire()
        try:
            pending = asyncio.create_task(image_gen.generate(cfg, engine, "fox"))
            # Let generate queue behind the lock before removal completes.
            await asyncio.sleep(0)
            image_gen.remove_model(cfg, "one")
        finally:
            engine.lock.release()
        return await pending

    try:
        result = asyncio.run(run())
    finally:
        engine.stop()

    assert result["model"] == "two"
    requests = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(requests) == 1
    assert str(image_gen.models_dir(cfg) / "b.gguf") in requests[0]["argv"]


def test_without_an_engine_the_help_names_the_fix(tmp_path, monkeypatch):
    monkeypatch.setattr(image_gen.shutil, "which", lambda name: None)
    found, reason = image_gen.find_engine(load_config(tmp_path))
    assert found is None and "kova config set images.engine" in reason


def test_gallery_names_are_confined(tmp_path):
    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "files"
    folder = image_gen.output_dir(cfg)
    folder.mkdir(parents=True)
    (tmp_path / "secret.png").write_bytes(image_gen.PNG_MAGIC)
    for bad in ["../secret.png", "secret.png", "2026-01-01-000000-x.png/../../secret.png", ""]:
        assert image_gen.image_path(cfg, bad) is None
    os.symlink(tmp_path / "secret.png", folder / "2026-01-01-000000-link.png")
    assert image_gen.image_path(cfg, "2026-01-01-000000-link.png") is None
    assert image_gen.gallery(cfg) == []


# -- routes and the chat tool -----------------------------------------------------

@pytest.fixture
def http(tmp_path, monkeypatch):
    monkeypatch.setenv("KOVA_HOME", str(tmp_path))
    cfg = load_config()
    app = create_app(cfg, transport=FakeModel([]).transport)
    with TestClient(app) as client:
        client.headers["Authorization"] = f"Bearer {ensure_token(cfg.home)}"
        yield client, app, cfg


def test_status_rates_every_model(http, monkeypatch):
    client, app, cfg = http
    monkeypatch.setattr(image_gen, "measure", lambda config: profile(8, ram=32))
    body = client.get("/images").json()
    assert body["recommended"] == "z-image-turbo-q4"
    assert {row["id"] for row in body["models"]} == {m.id for m in image_gen.CATALOG}
    assert body["active"] is None and body["enabled"] is False
    assert set(body["hardware"]) == {"gpu", "vram_bytes", "ram_bytes", "free_disk", "os"}
    assert body["backend"]["id"] == "stable-diffusion.cpp"
    assert body["backend"]["capabilities"]["seed"] is True
    assert body["backend"]["capabilities"]["image_editing"] is False
    assert body["backend"]["editing_enabled"] is False
    assert body["backend"]["edit_model"] == ""


def test_image_backend_contract_reports_capabilities_without_probing_network(engine_home):
    cfg, _ = engine_home
    engine = image_gen.ImageEngine(cfg)

    local = image_gen.select_backend(cfg, engine).capabilities
    assert local.id == "stable-diffusion.cpp"
    assert local.remote is False
    assert local.uses_local_model is True
    assert local.seed and local.steps and local.negative_prompt
    assert local.image_editing is False
    assert local.progress is False and local.cancellation is False

    cfg.images_server = "https://images.example"
    configured_backend = image_gen.select_backend(cfg, engine)
    configured = configured_backend.capabilities
    assert configured.id == "openai-compatible"
    assert configured.remote is True
    assert configured.uses_local_model is False
    assert configured.seed is False and configured.steps is False
    assert configured.negative_prompt is False and configured.image_editing is False
    assert configured.progress is False and configured.cancellation is False

    cfg.images_server = "http://127.0.0.1:1234"
    loopback = image_gen.select_backend(cfg, engine).capabilities
    assert loopback.remote is False
    assert loopback.uses_local_model is False
    assert loopback.id == "openai-compatible"



def test_markup_editing_is_explicitly_opt_in_and_model_gated(engine_home):
    cfg, _ = engine_home
    engine = image_gen.ImageEngine(cfg)
    cfg.images_server = "https://images.example"
    assert image_gen.select_backend(cfg, engine).capabilities.image_editing is False
    cfg.images_editing = True
    cfg.images_edit_model = "gpt-image-2.6-sunburst"
    assert image_gen.select_backend(cfg, engine).capabilities.image_editing is True
    cfg.images_edit_model = "unsupported-model"
    assert image_gen.select_backend(cfg, engine).capabilities.image_editing is False
    cfg.images_edit_model = "gpt-image-2.6-flare"
    cfg.images_server = ""
    assert image_gen.select_backend(cfg, engine).capabilities.image_editing is False


def test_markup_edit_sends_original_and_transparent_overlay_and_keeps_source(engine_home):
    cfg, _ = engine_home
    cfg.images_server = "https://images.example"
    cfg.images_editing = True
    cfg.images_edit_model = "gpt-image-2.6-sunburst"
    original = png_ihdr(64, 48, color_type=2)
    markup = png_ihdr(64, 48, color_type=6)
    output = png_ihdr(64, 48, color_type=2)
    source = image_gen._save(cfg, original, {"prompt": "original landscape"})
    requests = []

    def respond(request):
        body = request.read()
        requests.append((request, body))
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(output).decode("ascii")}]})

    engine = image_gen.ImageEngine(cfg, transport=httpx.MockTransport(respond))
    row = asyncio.run(image_gen.edit(
        cfg, engine, "Remove the marked object and restore the background.",
        source_name=source["name"], markup=markup,
    ))

    assert len(requests) == 1
    request, body = requests[0]
    assert request.method == "POST"
    assert request.url == "https://images.example/v1/images/edits"
    assert b'name="model"' in body and b'gpt-image-2.6-sunburst' in body
    assert b'name="quality"' in body and b'medium' in body
    assert b'name="image"; filename="original.png"' in body
    assert b'name="markup"; filename="markup.png"' in body
    assert original in body and markup in body
    assert row["operation"] == "edit"
    assert row["parent"] == source["name"]
    assert row["model"] == "gpt-image-2.6-sunburst"
    assert image_gen.read_image(cfg, source["name"]) == original
    assert image_gen.image_path(cfg, row["name"]).read_bytes() == output
    assert {item["name"] for item in image_gen.gallery(cfg)} == {source["name"], row["name"]}


def test_markup_edit_rejects_mismatched_or_opaque_overlays_before_network(engine_home):
    cfg, _ = engine_home
    cfg.images_server = "https://images.example"
    cfg.images_editing = True
    cfg.images_edit_model = "gpt-image-2.6-flare"
    source = png_ihdr(64, 48)
    engine = image_gen.ImageEngine(cfg, transport=httpx.MockTransport(
        lambda _request: (_ for _ in ()).throw(AssertionError("network must not be used"))))
    backend = image_gen.select_backend(cfg, engine)
    with pytest.raises(image_gen.ImageGenError, match="same dimensions"):
        asyncio.run(backend.edit(image_gen.ImageGenerationRequest(
            prompt="edit", operation="edit", source_image=source,
            markup_image=png_ihdr(32, 32, color_type=6))))
    with pytest.raises(image_gen.ImageGenError, match="alpha channel"):
        asyncio.run(backend.edit(image_gen.ImageGenerationRequest(
            prompt="edit", operation="edit", source_image=source,
            markup_image=png_ihdr(64, 48, color_type=2))))


def test_backends_explicitly_reject_unsupported_edit_progress_and_cancellation(engine_home):
    cfg, _ = engine_home
    requests = []
    engine = image_gen.ImageEngine(
        cfg, transport=httpx.MockTransport(lambda request: requests.append(request)
                                            or httpx.Response(200, json={"data": []})))

    async def rejects_unimplemented_capabilities(backend):
        edit = image_gen.ImageGenerationRequest(
            prompt="edit this", operation="edit", source_image=b"reference")
        with pytest.raises(image_gen.ImageGenError):
            await backend.edit(edit)
        with pytest.raises(image_gen.ImageGenError, match="does not report generation progress"):
            await backend.generate(
                image_gen.ImageGenerationRequest(prompt="a fox"),
                on_progress=lambda event: None,
            )
        assert await backend.cancel("request-1") is False

    local_backend = image_gen.select_backend(cfg, engine)
    asyncio.run(rejects_unimplemented_capabilities(local_backend))
    cfg.images_server = "https://images.example"
    configured_backend = image_gen.select_backend(cfg, engine)
    asyncio.run(rejects_unimplemented_capabilities(configured_backend))
    assert requests == []




def test_status_reports_selected_backend_capabilities(http, monkeypatch):
    client, app, cfg = http
    monkeypatch.setattr(image_gen, "measure", lambda config: profile(8, ram=32))

    local = client.get("/images").json()
    assert local["backend"]["id"] == "stable-diffusion.cpp"
    assert local["backend"]["remote"] is False
    assert local["backend"]["capabilities"]["seed"] is True

    cfg.images_server = "https://images.example"
    configured = client.get("/images").json()
    assert configured["engine"]["source"] == "server"
    assert configured["backend"]["id"] == "openai-compatible"
    assert configured["backend"]["remote"] is True
    assert configured["backend"]["uses_local_model"] is False
    assert configured["backend"]["capabilities"] == {
        "seed": False, "steps": False, "negative_prompt": False,
        "image_editing": False, "progress": False, "cancellation": False,
    }


def test_image_model_removal_serializes_with_engine_use(http, monkeypatch):
    client, app, cfg = http

    class TrackingLock:
        def __init__(self):
            self.held = False

        async def __aenter__(self):
            assert not self.held
            self.held = True

        async def __aexit__(self, *_):
            self.held = False

    class TrackingEngine:
        def __init__(self):
            self.lock = TrackingLock()
            self.stopped = False

        def status(self):
            assert self.lock.held
            return {"model": "sd15"}

        def stop(self):
            if self.stopped:
                return
            assert self.lock.held
            self.stopped = True

    image_engine = TrackingEngine()
    app.state.image_engine = image_engine
    removed = []

    def remove_model(config, model_id):
        removed.append((model_id, image_engine.lock.held))

    monkeypatch.setattr(image_gen, "remove_model", remove_model)
    response = client.delete("/images/models/sd15")
    assert response.status_code == 200 and response.json() == {"removed": "sd15"}
    assert image_engine.stopped
    assert removed == [("sd15", True)]
    assert image_engine.lock.held is False



def test_image_edit_settings_require_a_configured_server_and_supported_model(http):
    client, app, cfg = http
    blocked = client.patch("/images/settings", json={
        "enabled": True, "model": "gpt-image-2.6-sunburst",
    })
    assert blocked.status_code == 422
    assert "configured image server" in blocked.json()["detail"]

    cfg.images_server = "http://127.0.0.1:8188"
    enabled = client.patch("/images/settings", json={
        "enabled": True, "model": "gpt-image-2.6-sunburst",
    })
    assert enabled.status_code == 200
    assert enabled.json()["backend"]["editing_enabled"] is True
    assert enabled.json()["backend"]["capabilities"]["image_editing"] is True
    assert cfg.images_editing is True
    assert cfg.images_edit_model == "gpt-image-2.6-sunburst"

    rejected = client.patch("/images/settings", json={
        "enabled": True, "model": "arbitrary-model",
    })
    assert rejected.status_code == 422
    assert cfg.images_edit_model == "gpt-image-2.6-sunburst"


def test_image_edit_route_receives_original_gallery_name_and_png_markup(http, monkeypatch):
    client, app, cfg = http
    cfg.images_server = "http://127.0.0.1:8188"
    cfg.images_editing = True
    cfg.images_edit_model = "gpt-image-2.6-sunburst"
    cfg.files_path = cfg.home / "files"
    original = png_ihdr(64, 48)
    source = image_gen._save(cfg, original, {"prompt": "source image"})
    markup = png_ihdr(64, 48, color_type=6)
    calls = {}

    async def fake_edit(config, engine, prompt, *, source_name, markup):
        calls.update(source_name=source_name, prompt=prompt, markup=markup)
        return {"name": "2026-12-22-000001-edited-image.png", "operation": "edit"}

    monkeypatch.setattr(image_gen, "edit", fake_edit)
    response = client.post(
        "/images/edit",
        data={"source": source["name"], "prompt": "Remove the circled object."},
        files={"markup": ("markup.png", markup, "image/png")},
    )
    assert response.status_code == 200
    assert response.json()["operation"] == "edit"
    assert calls == {
        "source_name": source["name"],
        "prompt": "Remove the circled object.",
        "markup": markup,
    }
    assert image_gen.read_image(cfg, source["name"]) == original


def test_routes_refuse_what_they_cannot_do(http):
    client, app, cfg = http
    assert client.post("/images/generate", json={"prompt": "a fox"}).status_code == 422
    assert client.post("/images/models/nope/install").status_code == 404
    assert client.put("/images/active", json={"model": "sd15"}).status_code == 422
    assert client.get("/images/files/..%2Ftoken").status_code == 404
    assert client.get("/images/gallery").json() == []



def test_negative_prompt_is_not_silently_truncated(tmp_path):
    cfg = load_config(tmp_path)
    engine = image_gen.ImageEngine(cfg)
    with pytest.raises(image_gen.ImageGenError, match="negative prompt"):
        asyncio.run(image_gen.generate(cfg, engine, "a fox", negative="x" * (image_gen.MAX_PROMPT + 1)))


def test_image_chat_tool_exposes_and_forwards_generation_controls(http, monkeypatch):
    client, app, cfg = http
    preview = client.post("/extensions/catalog/images/preview", json={}).json()
    assert client.post("/extensions/install", json={"ticket": preview["ticket"]}).status_code == 200
    tool = app.state.agent.tools[image_routes.TOOL]
    properties = tool.parameters["properties"]
    assert {"prompt", "size", "seed", "steps", "negative"} == set(properties)
    assert properties["seed"]["minimum"] == 0 and properties["seed"]["maximum"] == 2147483647
    assert properties["steps"]["minimum"] == 1 and properties["steps"]["maximum"] == 60

    received = {}

    async def fake_generate(config, runtime, prompt, *, size=None, seed=None, steps=None, negative=None):
        received.update(prompt=prompt, size=size, seed=seed, steps=steps, negative=negative)
        return {"name": "2026-12-21-120000-test.png", "width": 768, "height": 1024,
                "model": "sd15", "seed": seed, "prompt": prompt}

    monkeypatch.setattr(image_gen, "generate", fake_generate)
    result = asyncio.run(tool.run({"prompt": "a tiny cabin in a forest", "size": "768x1024",
                                   "seed": 0, "steps": 24, "negative": "blurry"}))
    assert received == {"prompt": "a tiny cabin in a forest", "size": "768x1024", "seed": 0,
                        "steps": 24, "negative": "blurry"}
    assert "2026-12-21-120000-test.png" in result


def test_image_chat_tool_rejects_local_options_for_configured_remote_server(http):
    client, app, cfg = http
    preview = client.post("/extensions/catalog/images/preview", json={}).json()
    assert client.post("/extensions/install", json={"ticket": preview["ticket"]}).status_code == 200
    cfg.images_server = "http://127.0.0.1:1234"
    tool = app.state.agent.tools[image_routes.TOOL]
    with pytest.raises(image_routes.ToolError, match="only supported by the local image engine"):
        asyncio.run(tool.run({"prompt": "a fox", "seed": 0}))


def test_image_chat_tool_rejects_out_of_range_generation_settings(http):
    client, app, cfg = http
    preview = client.post("/extensions/catalog/images/preview", json={}).json()
    assert client.post("/extensions/install", json={"ticket": preview["ticket"]}).status_code == 200
    tool = app.state.agent.tools[image_routes.TOOL]
    with pytest.raises(image_routes.ToolError, match="Invalid image-generation settings"):
        asyncio.run(tool.run({"prompt": "a fox", "steps": 61}))


def test_image_generation_route_requires_strict_integer_controls():
    body = image_routes.GenerateBody
    for payload in (
        {"prompt": "a fox", "seed": True},
        {"prompt": "a fox", "seed": 1.5},
        {"prompt": "a fox", "seed": "12"},
        {"prompt": "a fox", "steps": False},
        {"prompt": "a fox", "steps": 2.5},
        {"prompt": "a fox", "steps": "12"},
    ):
        with pytest.raises(image_routes.ValidationError):
            body.model_validate(payload)

def test_the_images_plugin_switches_the_chat_tool(http):
    client, app, cfg = http
    # Read the registry afresh each time: reloading MCP servers replaces the dict.
    assert image_routes.TOOL not in app.state.agent.tools
    preview = client.post("/extensions/catalog/images/preview", json={}).json()
    assert preview["plugin"]["commands"][0]["name"] == "imagine"
    assert client.post("/extensions/install", json={"ticket": preview["ticket"]}).status_code == 200
    assert app.state.agent.tools[image_routes.TOOL].external  # asks before each picture
    assert client.get("/images").json()["enabled"] is True
    assert client.patch("/extensions/plugins/images", json={"enabled": False}).status_code == 200
    assert image_routes.TOOL not in app.state.agent.tools


def test_the_bundled_images_plugin_is_pinned():
    item = catalog.load("bundled").get("images")
    staged = catalog.stage(item)
    try:
        assert staged.plugin.name == "images" and staged.plugin.version == item.version
    finally:
        staged.cleanup()
    assert [p.name for p in plugins.installed(Path("/nonexistent"))] == []


def test_png_dimensions_accepts_valid_bounded_ihdr():
    assert image_gen._png_dimensions(png_ihdr(1024, 768)) == (1024, 768)
    assert image_gen._png_dimensions(png_ihdr(8192, 1)) == (8192, 1)


@pytest.mark.parametrize("width,height", [
    (0, 1), (1, 0), (8193, 1), (1, 8193), (8192, 8192), (10_000_000, 1),
])


def test_png_dimensions_rejects_oversized_or_invalid_dimensions(width, height):
    assert image_gen._png_dimensions(png_ihdr(width, height)) is None


def test_png_dimensions_rejects_missing_truncated_or_corrupt_ihdr():
    valid = png_ihdr(64, 64)
    assert image_gen._png_dimensions(image_gen.PNG_MAGIC) is None
    assert image_gen._png_dimensions(valid[:30]) is None
    corrupt_crc = valid[:-1] + bytes([valid[-1] ^ 0xFF])
    assert image_gen._png_dimensions(corrupt_crc) is None
    wrong_chunk = valid[:12] + b"JHDR" + valid[16:]
    assert image_gen._png_dimensions(wrong_chunk) is None

@pytest.mark.parametrize("options", [
    {"bit_depth": 3, "color_type": 2},
    {"bit_depth": 16, "color_type": 3},
    {"color_type": 1},
    {"compression": 1},
    {"filter_method": 1},
    {"interlace": 2},
])


def test_png_dimensions_rejects_invalid_ihdr_format_fields(options):
    assert image_gen._png_dimensions(png_ihdr(64, 64, **options)) is None


def test_save_rejects_png_with_excessive_dimensions_before_creating_gallery(tmp_path):
    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "files"
    with pytest.raises(image_gen.ImageGenError, match="supported dimensions"):
        image_gen._save(cfg, png_ihdr(9000, 9000), {"prompt": "too large"})
    assert not image_gen.output_dir(cfg).exists()


# -- the catalog and fit ----------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="directory symlink creation may require elevated Windows privileges")
def test_image_output_directory_symlink_is_rejected_for_read_and_write(tmp_path):
    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "files"
    cfg.files_path.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    name = "2026-12-21-120000-outside-image.png"
    (outside / name).write_bytes(image_gen.PNG_MAGIC + b"fixture")
    (cfg.files_path / image_gen.IMAGES_FOLDER).symlink_to(outside, target_is_directory=True)

    assert image_gen.gallery(cfg) == []
    assert image_gen.image_path(cfg, name) is None
    with pytest.raises(image_gen.ImageGenError, match="managed Images folder is unsafe"):
        image_gen._save(cfg, png_ihdr(32, 32), {"prompt": "new picture"})
    assert sorted(path.name for path in outside.iterdir()) == [name]


def test_image_output_directory_accepts_a_normal_managed_folder(tmp_path):
    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "files"
    row = image_gen._save(cfg, png_ihdr(32, 32), {"prompt": "managed picture"})
    assert image_gen.image_path(cfg, row["name"]) is not None
    assert image_gen.gallery(cfg)[0]["name"] == row["name"]


# -- transactional image saves ----------------------------------------------------


def test_save_removes_partial_image_when_sidecar_commit_fails(tmp_path, monkeypatch):
    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "files"
    original_replace = image_gen.os.replace
    calls = 0

    def fail_second_replace(source, destination):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated sidecar failure")
        return original_replace(source, destination)

    monkeypatch.setattr(image_gen.os, "replace", fail_second_replace)
    with pytest.raises(image_gen.ImageGenError, match="could not be saved"):
        image_gen._save(cfg, png_ihdr(32, 32), {"prompt": "atomic save"})
    folder = image_gen.output_dir(cfg)
    assert list(folder.glob("*.png")) == []
    assert list(folder.glob("*.json")) == []
    assert list(folder.glob(".*.part")) == []
    assert list(folder.glob(".*.reserve")) == []


def test_save_writes_picture_and_sidecar(tmp_path):
    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "files"
    row = image_gen._save(cfg, png_ihdr(32, 32), {"prompt": "atomic save"})
    picture = image_gen.image_path(cfg, row["name"])
    sidecar = image_gen.output_dir(cfg) / (row["name"][:-4] + ".json")
    assert picture and picture.read_bytes() == png_ihdr(32, 32)
    assert json.loads(sidecar.read_text(encoding="utf-8"))["prompt"] == "atomic save"


def test_concurrent_image_saves_reserve_distinct_filenames(tmp_path, monkeypatch):
    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "files"
    candidate = "2026-12-21-120000-same-picture.png"
    barrier = threading.Barrier(2)
    real_open = Path.open

    class FixedMoment:
        @staticmethod
        def strftime(_format):
            return "2026-12-21-120000"

    class FixedDateTime:
        @staticmethod
        def now():
            return FixedMoment()

    def synchronized_open(path, mode="r", *args, **kwargs):
        if Path(path).name == f".{candidate}.reserve" and mode == "x":
            barrier.wait(timeout=10)
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(image_gen, "datetime", FixedDateTime)
    monkeypatch.setattr(Path, "open", synchronized_open)
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(
            lambda _index: image_gen._save(cfg, png_ihdr(32, 32), {"prompt": "same picture"}),
            range(2),
        ))

    names = {row["name"] for row in rows}
    assert names == {candidate, "2026-12-21-120000-same-picture-2.png"}
    assert len(image_gen.gallery(cfg)) == 2
    assert list(image_gen.output_dir(cfg).glob(".*.reserve")) == []


# -- bounded image-server responses -----------------------------------------------


def test_image_response_rejects_excessive_content_length(monkeypatch):
    monkeypatch.setattr(image_gen, "MAX_IMAGE_RESPONSE_BYTES", 64)
    response = httpx.Response(200, headers={"content-length": "65"}, content=b"{}")
    with pytest.raises(image_gen.ImageGenError, match="too large"):
        asyncio.run(image_gen._read_image_response(response))


def test_image_response_caps_streamed_bytes_without_content_length(monkeypatch):
    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * 40
            yield b"y" * 25

        async def aclose(self):
            return None

    monkeypatch.setattr(image_gen, "MAX_IMAGE_RESPONSE_BYTES", 64)
    response = httpx.Response(200, stream=Chunks())
    with pytest.raises(image_gen.ImageGenError, match="too large"):
        asyncio.run(image_gen._read_image_response(response))


def test_image_response_accepts_a_bounded_png_and_rejects_bad_base64():
    png = png_ihdr(32, 32)
    body = json.dumps({"data": [{"b64_json": __import__("base64").b64encode(png).decode()}]})
    response = httpx.Response(200, content=body)
    assert asyncio.run(image_gen._read_image_response(response)) == png
    malformed = httpx.Response(200, json={"data": [{"b64_json": "not base64!"}]})
    with pytest.raises(image_gen.ImageGenError, match="invalid image response"):
        asyncio.run(image_gen._read_image_response(malformed))


# -- the engine and generating ----------------------------------------------------

@pytest.mark.skipif(os.name == "nt", reason="symlink creation may require elevated Windows privileges")
def test_gallery_does_not_follow_metadata_sidecar_symlinks(tmp_path):
    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "files"
    folder = image_gen.output_dir(cfg)
    folder.mkdir(parents=True)
    name = "2026-12-21-090000-safe-image.png"
    (folder / name).write_bytes(png_ihdr(32, 32))
    secret = tmp_path / "unrelated.json"
    secret.write_text(json.dumps({"prompt": "unrelated private metadata", "seed": 123}), encoding="utf-8")
    (folder / (name[:-4] + ".json")).symlink_to(secret)

    rows = image_gen.gallery(cfg)
    assert len(rows) == 1 and rows[0]["name"] == name
    assert "prompt" not in rows[0] and "seed" not in rows[0]


def test_gallery_still_reads_regular_metadata_sidecars(tmp_path):
    cfg = load_config(tmp_path)
    cfg.files_path = tmp_path / "files"
    folder = image_gen.output_dir(cfg)
    folder.mkdir(parents=True)
    name = "2026-12-21-090001-image.png"
    (folder / name).write_bytes(png_ihdr(32, 32))
    (folder / (name[:-4] + ".json")).write_text(
        json.dumps({"prompt": "ordinary image", "seed": 7, "ignored": "not returned"}), encoding="utf-8")

    rows = image_gen.gallery(cfg)
    assert rows == [{"name": name, "prompt": "ordinary image", "negative": None, "model": None,
                     "width": None, "height": None, "seed": 7, "steps": None, "seconds": None,
                     "created": None, "operation": None, "parent": None}]


# -- routes and the chat tool -----------------------------------------------------
