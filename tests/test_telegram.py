import asyncio
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from app import telegram_bot as bot
from app.errors import UserError
from app.jobs import JobStore
from app.sources import Source


def result(transcript="Bonjour à tous.", **extra):
    base = {
        "transcript": transcript,
        "language": "fr",
        "method": "subtitles",
        "notice": None if transcript else "Aucune parole détectée dans ce média.",
        "source": {"platform": "youtube", "title": "Ma vidéo", "url": "https://youtu.be/abc"},
        "caption": None,
    }
    base.update(extra)
    return base


class Status:
    def __init__(self, text):
        self.text = text
        self.kwargs = {}

    async def edit_text(self, text, **kwargs):
        self.text = text
        self.kwargs = kwargs


class Message:
    def __init__(self, text=None, **media):
        self.text = text
        self.caption = None
        self.video = self.video_note = self.voice = self.audio = self.document = None
        for key, value in media.items():
            setattr(self, key, value)
        self.replies = []
        self.documents = []

    async def reply_text(self, text, **kwargs):
        status = Status(text)
        self.replies.append(status)
        return status

    async def reply_document(self, **kwargs):
        self.documents.append(kwargs)


def make_context(settings):
    return SimpleNamespace(
        bot_data={"settings": settings, "jobs": JobStore()},
        application=SimpleNamespace(create_task=lambda coro: asyncio.ensure_future(coro)),
    )


def make_update(message, user_id=42):
    return SimpleNamespace(effective_message=message, effective_user=SimpleNamespace(id=user_id))


def test_header_line():
    assert bot.header_line(result()) == "📝 YouTube · Ma vidéo · sous-titres"


def test_keyboard_prefills_short_transcripts(settings):
    markup = bot.keyboard(result(), "job1", settings)
    urls = [button.url for row in markup.inline_keyboard for button in row]
    assert unquote(urls[0]) == "https://chatgpt.com/?q=Bonjour à tous."
    assert unquote(urls[1]) == "https://claude.ai/new?q=Bonjour à tous."
    assert urls[2] == "https://gemini.google.com/app"
    assert urls[3] == "https://transcript.example/?job=job1"


def test_keyboard_long_transcript_uses_home_pages(settings):
    markup = bot.keyboard(result("mot " * 2000), "job1", settings)
    urls = [button.url for row in markup.inline_keyboard for button in row]
    assert urls[:2] == ["https://chatgpt.com/", "https://claude.ai/new"]


def test_link_message_gets_transcript(monkeypatch, settings):
    async def fake_resolve(text):
        return Source(text, "youtube")

    async def fake_run_url(source, s, on_stage):
        on_stage("transcribing")
        return result()

    monkeypatch.setattr(bot, "resolve", fake_resolve)
    monkeypatch.setattr(bot, "run_url", fake_run_url)
    message = Message("regarde https://youtu.be/abc")
    asyncio.run(bot.on_message(make_update(message), make_context(settings)))
    status = message.replies[0]
    assert status.text.startswith("📝 YouTube · Ma vidéo")
    assert status.text.endswith("Bonjour à tous.")
    assert status.kwargs["reply_markup"] is not None


def test_long_transcript_sent_as_file(monkeypatch, settings):
    async def fake_resolve(text):
        return Source(text, "youtube")

    async def fake_run_url(source, s, on_stage):
        return result("phrase longue. " * 600)

    monkeypatch.setattr(bot, "resolve", fake_resolve)
    monkeypatch.setattr(bot, "run_url", fake_run_url)
    message = Message("https://youtu.be/abc")
    asyncio.run(bot.on_message(make_update(message), make_context(settings)))
    assert len(message.documents) == 1
    document = message.documents[0]
    assert document["filename"] == "transcript.txt"
    assert len(document["caption"]) <= bot.TELEGRAM_CAPTION_LIMIT
    assert document["document"].getvalue().decode().startswith("phrase longue.")


def test_no_speech_shows_caption(monkeypatch, settings):
    async def fake_resolve(text):
        return Source(text, "instagram")

    async def fake_run_url(source, s, on_stage):
        return result("", caption="200 g de farine")

    monkeypatch.setattr(bot, "resolve", fake_resolve)
    monkeypatch.setattr(bot, "run_url", fake_run_url)
    message = Message("https://www.instagram.com/reel/abc/")
    asyncio.run(bot.on_message(make_update(message), make_context(settings)))
    text = message.replies[0].text
    assert "Aucune parole détectée" in text and "200 g de farine" in text


def test_pipeline_error_is_shown(monkeypatch, settings):
    async def fake_resolve(text):
        raise UserError("Ce lien n'est pas accepté.")

    monkeypatch.setattr(bot, "resolve", fake_resolve)
    message = Message("http://localhost/x")
    asyncio.run(bot.on_message(make_update(message), make_context(settings)))
    assert message.replies[0].text == "❌ Ce lien n'est pas accepté."


def test_video_upload(monkeypatch, settings):
    class TgFile:
        async def download_as_bytearray(self):
            return bytearray(b"video")

    async def get_file():
        return TgFile()

    seen = {}

    async def fake_run_upload(data, filename, s, on_stage):
        seen["args"] = (data, filename)
        return result(method="whisper")

    monkeypatch.setattr(bot, "run_upload", fake_run_upload)
    video = SimpleNamespace(file_name=None, file_size=5, get_file=get_file)
    message = Message(video=video)
    asyncio.run(bot.on_message(make_update(message), make_context(settings)))
    assert seen["args"] == (b"video", "video.mp4")
    assert "Whisper" in message.replies[0].text


def test_file_too_big_for_telegram(settings):
    video = SimpleNamespace(file_name="big.mp4", file_size=50 * 1024 * 1024)
    message = Message(video=video)
    asyncio.run(bot.on_message(make_update(message), make_context(settings)))
    assert "20 Mo" in message.replies[0].text


def test_private_bot(settings):
    settings.telegram_allowed_users = "1, 2"
    message = Message("https://youtu.be/abc")
    asyncio.run(bot.on_message(make_update(message, user_id=99), make_context(settings)))
    assert "99" in message.replies[0].text and "privé" in message.replies[0].text


def test_plain_text_gets_help(settings):
    message = Message("salut")
    asyncio.run(bot.on_message(make_update(message), make_context(settings)))
    assert message.replies[0].text == bot.HELP


def test_webhook_secret_is_derived_from_token(settings):
    settings.telegram_bot_token = "123:ABC"
    secret = settings.webhook_secret
    assert secret and "123" not in secret and len(secret) == 48
    settings.telegram_webhook_secret = "explicit"
    assert settings.webhook_secret == "explicit"
