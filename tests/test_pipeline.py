import asyncio

import pytest

from app import pipeline
from app.errors import UserError
from app.fetch import FetchResult
from app.sources import Source
from app.transcribe import Transcript

SOURCE = Source("https://www.instagram.com/reel/abc/", "instagram")


def fake_fetch(**fields):
    def _fetch(source, workdir, settings):
        return FetchResult(platform=source.platform, url=source.url, title="Titre", author="moi", duration=42.4, **fields)

    return _fetch


@pytest.fixture
def no_audio_work(monkeypatch):
    monkeypatch.setattr(pipeline.audio, "prepare", lambda path, workdir, max_seconds: [path])
    monkeypatch.setattr(pipeline, "transcribe", lambda chunks, settings: Transcript("Texte parlé.", "fr", "whisper"))


def run(coro):
    return asyncio.run(coro)


def test_subtitles_result(monkeypatch, settings):
    monkeypatch.setattr(pipeline, "fetch_source", fake_fetch(subtitles_text="Sous-titres", language="en", caption="Légende"))
    stages = []
    result = run(pipeline.run_url(SOURCE, settings, stages.append))
    assert result["transcript"] == "Sous-titres"
    assert result["method"] == "subtitles"
    assert result["language"] == "en"
    assert result["caption"] == "Légende"
    assert result["source"] == {"platform": "instagram", "url": SOURCE.url, "title": "Titre", "author": "moi", "duration": 42}
    assert stages == ["fetching"]


def test_audio_is_transcribed(monkeypatch, settings, no_audio_work):
    monkeypatch.setattr(pipeline, "fetch_source", fake_fetch(audio_path="/tmp/a.m4a"))
    stages = []
    result = run(pipeline.run_url(SOURCE, settings, stages.append))
    assert (result["transcript"], result["method"], result["language"]) == ("Texte parlé.", "whisper", "fr")
    assert result["notice"] is None
    assert stages == ["fetching", "transcribing"]


def test_post_text_result(monkeypatch, settings):
    monkeypatch.setattr(pipeline, "fetch_source", fake_fetch(post_text="Un tweet", caption="Un tweet"))
    result = run(pipeline.run_url(SOURCE, settings))
    assert result["method"] == "post_text"
    assert result["transcript"] == "Un tweet"
    assert result["caption"] is None


def test_no_speech_keeps_caption(monkeypatch, settings):
    monkeypatch.setattr(pipeline, "fetch_source", fake_fetch(audio_path="/tmp/a.m4a", caption="Recette : 200 g de farine"))
    monkeypatch.setattr(pipeline.audio, "prepare", lambda path, workdir, max_seconds: [path])
    monkeypatch.setattr(pipeline, "transcribe", lambda chunks, settings: Transcript("", None, "whisper"))
    result = run(pipeline.run_url(SOURCE, settings))
    assert result["transcript"] == ""
    assert result["notice"] == pipeline.NO_SPEECH
    assert result["caption"] == "Recette : 200 g de farine"


def test_nothing_usable(monkeypatch, settings):
    monkeypatch.setattr(pipeline, "fetch_source", fake_fetch())
    with pytest.raises(UserError):
        run(pipeline.run_url(SOURCE, settings))


YOUTUBE = Source("https://youtu.be/dQw4w9WgXcQ", "youtube")
WATCH = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def test_blocked_youtube_is_transcribed_from_its_link(monkeypatch, settings):
    monkeypatch.setattr(pipeline, "fetch_source", fake_fetch(remote_video_url=WATCH, caption="Liens de la chaîne"))
    seen = []

    def remote(url, s):
        seen.append(url)
        return Transcript("Ce qui est dit dans la vidéo.", "fr", "gemini")

    monkeypatch.setattr(pipeline, "transcribe_remote_video", remote)
    stages = []
    result = run(pipeline.run_url(YOUTUBE, settings, stages.append))
    assert seen == [WATCH]
    assert (result["transcript"], result["method"]) == ("Ce qui est dit dans la vidéo.", "gemini")
    assert result["caption"] == "Liens de la chaîne"
    assert stages == ["fetching", "transcribing"]


def test_blocked_youtube_too_long(monkeypatch, settings):
    def long_video(source, workdir, s):
        return FetchResult(platform="youtube", url=WATCH, duration=3 * 3600, remote_video_url=WATCH)

    monkeypatch.setattr(pipeline, "fetch_source", long_video)
    monkeypatch.setattr(pipeline, "transcribe_remote_video", lambda url, s: pytest.fail("should not transcribe"))
    with pytest.raises(UserError, match="trop longue"):
        run(pipeline.run_url(YOUTUBE, settings))


def test_upload(settings, no_audio_work):
    stages = []
    result = run(pipeline.run_upload(b"data", "C:\\Users\\me\\clip.MOV", settings, stages.append))
    assert result["source"]["platform"] == "upload"
    assert result["source"]["title"] == "clip.MOV"
    assert result["transcript"] == "Texte parlé."
    assert stages == ["transcribing"]


@pytest.mark.parametrize("name, data", [("notes.pdf", b"x"), ("clip.mp4", b"")])
def test_upload_rejected(settings, name, data):
    with pytest.raises(UserError):
        run(pipeline.run_upload(data, name, settings))


def test_concurrency_is_limited(monkeypatch, settings):
    settings.max_concurrent_jobs = 1
    active = {"now": 0, "max": 0}

    def slow_fetch(source, workdir, s):
        import time

        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        time.sleep(0.05)
        active["now"] -= 1
        return FetchResult(platform="x", url=source.url, subtitles_text="ok")

    monkeypatch.setattr(pipeline, "fetch_source", slow_fetch)

    async def both():
        await asyncio.gather(pipeline.run_url(SOURCE, settings), pipeline.run_url(SOURCE, settings))

    run(both())
    assert active["max"] == 1
