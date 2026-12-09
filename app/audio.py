"""ffmpeg helpers: turn any audio/video into small mono audio and split long recordings."""

from functools import lru_cache
import logging
import os
from pathlib import Path
import shutil
import subprocess
from typing import Optional

from app.errors import UserError

logger = logging.getLogger(__name__)

# Groq accepts 25 MB per request on the free tier and Gemini 20 MB inline: stay under both.
CHUNK_THRESHOLD_BYTES = 18 * 1024 * 1024
CHUNK_SECONDS = 600
FFMPEG_TIMEOUT = 900


@lru_cache
def ffmpeg_bin() -> Optional[str]:
    path = shutil.which("ffmpeg")
    if not path:
        try:  # local development without a system ffmpeg: fetch a static build once
            import static_ffmpeg

            static_ffmpeg.add_paths(weak=True)
            path = shutil.which("ffmpeg")
        except Exception as exc:  # noqa: BLE001
            logger.warning("ffmpeg not available: %s", exc)
    return path


def ffmpeg_dir() -> Optional[str]:
    path = ffmpeg_bin()
    return os.path.dirname(path) if path else None


def _ffprobe_bin() -> Optional[str]:
    ffmpeg_bin()
    return shutil.which("ffprobe")


def _require_ffmpeg() -> str:
    path = ffmpeg_bin()
    if not path:
        raise RuntimeError("ffmpeg is not installed")
    return path


def normalize(src: str, workdir: str) -> str:
    """Extract the audio track as 16 kHz mono MP3 at 48 kbps (~21 MB per hour)."""
    out = os.path.join(workdir, "audio.mp3")
    cmd = [
        _require_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
        "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "48k", out,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT)
    if proc.returncode != 0 or not os.path.isfile(out) or os.path.getsize(out) == 0:
        err = (proc.stderr or "").lower()
        logger.info("ffmpeg failed on %s: %s", src, err[-500:])
        if "does not contain any stream" in err or "matches no streams" in err or "no audio" in err:
            raise UserError("Ce média ne contient pas de piste audio.")
        raise UserError("Impossible de lire l'audio de ce fichier (format non reconnu ou fichier abîmé).")
    return out


def probe_duration(path: str) -> Optional[float]:
    ffprobe = _ffprobe_bin()
    if not ffprobe:
        return None
    proc = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
        capture_output=True, text=True, timeout=60,
    )
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


def split(path: str, workdir: str, threshold: int = CHUNK_THRESHOLD_BYTES, seconds: int = CHUNK_SECONDS) -> list[str]:
    """Return the file itself when small enough, otherwise ordered chunks of `seconds` each."""
    if os.path.getsize(path) <= threshold:
        return [path]
    pattern = os.path.join(workdir, "chunk_%03d.mp3")
    cmd = [
        _require_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
        "-i", path, "-f", "segment", "-segment_time", str(seconds), "-c", "copy", pattern,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=FFMPEG_TIMEOUT)
    chunks = sorted(str(p) for p in Path(workdir).glob("chunk_*.mp3") if p.stat().st_size > 0)
    if proc.returncode != 0 or not chunks:
        raise UserError("Impossible de découper l'audio pour la transcription.")
    return chunks


def prepare(src: str, workdir: str, max_seconds: int) -> list[str]:
    """Normalize, check the duration, and split: returns the audio files to transcribe, in order."""
    normalized = normalize(src, workdir)
    duration = probe_duration(normalized)
    if duration and duration > max_seconds:
        raise UserError(f"Audio trop long ({round(duration / 60)} min). Limite : {max_seconds // 60} min.")
    return split(normalized, workdir)
