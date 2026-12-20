"""Voice helpers: the ffmpeg step must work with real file names, not just stubs."""

import subprocess
from pathlib import Path

import pytest

from kova import voice


def _fake_ffmpeg(calls):
    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == "ffprobe":
            return subprocess.CompletedProcess(cmd, 0, stdout="12.0\n", stderr="")
        Path(cmd[-1]).write_bytes(b"RIFF" + b"\0" * 60)
        return subprocess.CompletedProcess(cmd, 0)
    return run


def test_format_audio_builds_input_name_from_format(monkeypatch):
    calls = []
    monkeypatch.setattr(voice.subprocess, "run", _fake_ffmpeg(calls))
    data = voice.format_audio(b"opus-bytes", "webm")
    assert data.startswith(b"RIFF")
    ffmpeg = next(call for call in calls if call[0] == "ffmpeg")
    assert Path(ffmpeg[ffmpeg.index("-i") + 1]).name == "in.webm"


def test_format_audio_rejects_empty_input():
    with pytest.raises(voice.TranscriptionError):
        voice.format_audio(b"", "webm")


def test_local_transcriber_reads_whisper_output(monkeypatch):
    monkeypatch.setattr(voice, "_which", lambda *names: "/usr/bin/" + names[0])

    def run(cmd, **kwargs):
        if cmd[0] == "ffprobe":
            return subprocess.CompletedProcess(cmd, 0, stdout="12.0\n", stderr="")
        if cmd[0] == "ffmpeg":
            Path(cmd[-1]).write_bytes(b"RIFF" + b"\0" * 60)
        else:
            Path(cmd[cmd.index("-of") + 1] + ".txt").write_text(" hello kova \n")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(voice.subprocess, "run", run)
    result = voice.LocalTranscriber().transcribe(b"opus-bytes", "webm")
    assert result.text == "hello kova"


def test_format_audio_rejects_audio_over_configured_duration(monkeypatch):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="61.0\n", stderr="")

    monkeypatch.setattr(voice.subprocess, "run", run)
    with pytest.raises(voice.TranscriptionError, match="too long"):
        voice.format_audio(b"opus-bytes", "webm", max_seconds=60)
    assert len(calls) == 1
    assert calls[0][0] == "ffprobe"


def test_format_audio_rejects_unknown_extension_before_conversion():
    with pytest.raises(voice.TranscriptionError, match="Unsupported audio format"):
        voice.format_audio(b"audio", "../../escape")


def test_format_audio_rejects_ffmpeg_failure(monkeypatch):
    def run(cmd, **kwargs):
        if cmd[0] == "ffprobe":
            return subprocess.CompletedProcess(cmd, 0, stdout="2.0\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1)

    monkeypatch.setattr(voice.subprocess, "run", run)
    with pytest.raises(voice.TranscriptionError, match="could not be converted"):
        voice.format_audio(b"opus-bytes", "webm")


def test_format_audio_times_out_when_probe_hangs(monkeypatch):
    def run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout=voice.PROBE_TIMEOUT)

    monkeypatch.setattr(voice.subprocess, "run", run)
    with pytest.raises(voice.TranscriptionError, match="inspection timed out"):
        voice.format_audio(b"opus-bytes", "webm")


def test_local_tts_returns_audio_that_survives_the_call(monkeypatch):
    monkeypatch.setattr(voice, "_which", lambda *names: "/usr/bin/" + names[0])

    def run(cmd, **kwargs):
        Path(cmd[cmd.index("-w") + 1]).write_bytes(b"RIFF" + b"\0" * 60)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(voice.subprocess, "run", run)
    path = voice.LocalTTS().speak("hello")
    try:
        assert path.is_file()
        assert path.read_bytes().startswith(b"RIFF")
    finally:
        path.unlink(missing_ok=True)


def test_local_tts_rejects_nonzero_exit(monkeypatch):
    monkeypatch.setattr(voice, "_which", lambda *names: "/usr/bin/" + names[0])
    monkeypatch.setattr(voice.subprocess, "run",
                        lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 1))
    with pytest.raises(voice.TranscriptionError, match="Speech synthesis failed"):
        voice.LocalTTS().speak("hello")


def test_local_tts_times_out(monkeypatch):
    monkeypatch.setattr(voice, "_which", lambda *names: "/usr/bin/" + names[0])

    def run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout=voice.TTS_TIMEOUT)

    monkeypatch.setattr(voice.subprocess, "run", run)
    with pytest.raises(voice.TranscriptionError, match="timed out"):
        voice.LocalTTS().speak("hello")
