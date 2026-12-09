"""One pipeline for every entry point: a link or a file in, a transcript out."""

import asyncio
from collections.abc import Callable
import logging
import os
import tempfile
from typing import Any, Optional

from app import audio
from app.config import Settings
from app.errors import UserError
from app.fetch import FetchResult, fetch_source
from app.sources import Source, parse_source
from app.transcribe import transcribe, transcribe_remote_video

logger = logging.getLogger(__name__)

StageCallback = Callable[[str], None]

ALLOWED_UPLOAD_EXTENSIONS = {
    ".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".3gp",
    ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".oga", ".opus", ".flac", ".amr",
}
NO_SPEECH = "Aucune parole détectée dans ce média."

_slots: Optional[asyncio.Semaphore] = None
_slots_loop: Optional[asyncio.AbstractEventLoop] = None


def _semaphore(size: int) -> asyncio.Semaphore:
    """One limiter per event loop, shared by the web API and the Telegram bot."""
    global _slots, _slots_loop
    loop = asyncio.get_running_loop()
    if _slots is None or _slots_loop is not loop:
        _slots, _slots_loop = asyncio.Semaphore(max(1, size)), loop
    return _slots


def _noop(_stage: str) -> None:
    pass


def _result(
    *,
    transcript: str,
    method: str,
    language: Optional[str],
    platform: str,
    url: Optional[str] = None,
    title: Optional[str] = None,
    author: Optional[str] = None,
    duration: Optional[float] = None,
    caption: Optional[str] = None,
) -> dict[str, Any]:
    transcript = (transcript or "").strip()
    return {
        "transcript": transcript,
        "language": language,
        "method": method,
        "notice": None if transcript else NO_SPEECH,
        "source": {
            "platform": platform,
            "url": url,
            "title": title,
            "author": author,
            "duration": round(duration) if duration else None,
        },
        "caption": caption if caption and caption.strip() != transcript else None,
    }


async def _transcribe_media(path: str, workdir: str, settings: Settings, on_stage: StageCallback):
    on_stage("transcribing")
    chunks = await asyncio.to_thread(audio.prepare, path, workdir, settings.max_duration_min * 60)
    return await asyncio.to_thread(transcribe, chunks, settings)


async def resolve(text: str) -> Source:
    """Validate the link off the event loop (it may resolve DNS)."""
    return await asyncio.to_thread(parse_source, text)


async def run_url(source: Source, settings: Settings, on_stage: StageCallback = _noop) -> dict[str, Any]:
    async with _semaphore(settings.max_concurrent_jobs):
        on_stage("fetching")
        with tempfile.TemporaryDirectory(prefix="transcript-") as workdir:
            fetched: FetchResult = await asyncio.to_thread(fetch_source, source, workdir, settings)
            meta = {
                "platform": fetched.platform,
                "url": fetched.url,
                "title": fetched.title,
                "author": fetched.author,
                "duration": fetched.duration,
                "caption": fetched.caption,
            }
            if fetched.subtitles_text:
                return _result(transcript=fetched.subtitles_text, method="subtitles", language=fetched.language, **meta)
            if fetched.audio_path:
                spoken = await _transcribe_media(fetched.audio_path, workdir, settings, on_stage)
                if spoken.text or not fetched.post_text:
                    return _result(transcript=spoken.text, method=spoken.engine, language=spoken.language, **meta)
            if fetched.remote_video_url:
                limit = settings.max_duration_min
                if fetched.duration and fetched.duration > limit * 60:
                    raise UserError(f"Vidéo trop longue ({round(fetched.duration / 60)} min). Limite : {limit} min.")
                on_stage("transcribing")
                spoken = await asyncio.to_thread(transcribe_remote_video, fetched.remote_video_url, settings)
                return _result(transcript=spoken.text, method=spoken.engine, language=spoken.language, **meta)
            if fetched.post_text:
                meta["caption"] = None
                return _result(transcript=fetched.post_text, method="post_text", language=fetched.language, **meta)
    raise UserError("Aucun contenu exploitable à ce lien.")


async def run_upload(data: bytes, filename: str, settings: Settings, on_stage: StageCallback = _noop) -> dict[str, Any]:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in ALLOWED_UPLOAD_EXTENSIONS:
        raise UserError("Format non pris en charge. Envoie une vidéo ou un audio (MP4, MOV, MP3, M4A, WAV…).")
    if not data:
        raise UserError("Le fichier est vide.")
    async with _semaphore(settings.max_concurrent_jobs):
        with tempfile.TemporaryDirectory(prefix="transcript-") as workdir:
            path = os.path.join(workdir, f"upload{ext}")
            with open(path, "wb") as fh:
                fh.write(data)
            spoken = await _transcribe_media(path, workdir, settings, on_stage)
    return _result(
        transcript=spoken.text,
        method=spoken.engine,
        language=spoken.language,
        platform="upload",
        title=os.path.basename(filename),
    )
