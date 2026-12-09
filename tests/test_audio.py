"""Runs the real ffmpeg (system one, or the static build from requirements-dev.txt)."""

import subprocess

import pytest

from app import audio
from app.errors import UserError

ffmpeg = audio.ffmpeg_bin()
pytestmark = pytest.mark.skipif(not ffmpeg, reason="ffmpeg not available")


def make_tone(path, seconds, video=False):
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    if video:
        cmd += ["-f", "lavfi", "-i", f"color=c=black:s=64x64:d={seconds}", "-shortest"]
    subprocess.run(cmd + [str(path)], check=True, capture_output=True)


def test_prepare_converts_video_to_small_mono_audio(tmp_path):
    src = tmp_path / "clip.mp4"
    make_tone(src, 3, video=True)
    chunks = audio.prepare(str(src), str(tmp_path), max_seconds=600)
    assert len(chunks) == 1 and chunks[0].endswith("audio.mp3")
    assert 2.5 < audio.probe_duration(chunks[0]) < 3.6


def test_split_long_audio(tmp_path):
    src = tmp_path / "long.wav"
    make_tone(src, 25)
    normalized = audio.normalize(str(src), str(tmp_path))
    chunks = audio.split(normalized, str(tmp_path), threshold=10, seconds=10)
    assert len(chunks) == 3
    assert chunks == sorted(chunks)


def test_too_long_is_refused(tmp_path):
    src = tmp_path / "tone.wav"
    make_tone(src, 5)
    with pytest.raises(UserError, match="trop long"):
        audio.prepare(str(src), str(tmp_path), max_seconds=2)


def test_garbage_file_gives_clear_error(tmp_path):
    src = tmp_path / "broken.mp4"
    src.write_bytes(b"this is not a video")
    with pytest.raises(UserError):
        audio.normalize(str(src), str(tmp_path))


def test_video_without_audio_track(tmp_path):
    src = tmp_path / "silent.mp4"
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1", str(src)],
        check=True, capture_output=True,
    )
    with pytest.raises(UserError, match="piste audio"):
        audio.normalize(str(src), str(tmp_path))
