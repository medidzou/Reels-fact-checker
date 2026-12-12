import io
import os
from pathlib import Path

import pytest
import yt_dlp

from app import fetch
from app.errors import UserError
from app.sources import Source

VTT = "WEBVTT\n\n00:00.000 --> 00:02.000\nBonjour tout le monde\n"


class FakeYDL:
    """Stands in for yt_dlp.YoutubeDL; behaviour set per test through class attributes."""

    info: dict = {}
    extract_error: str | None = None
    download_error: str | None = None
    warnings: list[str] = []
    subtitle_payload = VTT.encode()
    last_opts: dict = {}

    def __init__(self, opts):
        self.opts = opts
        FakeYDL.last_opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        for message in self.warnings:
            self.opts["logger"].warning(message)
        if self.extract_error:
            raise yt_dlp.utils.DownloadError(self.extract_error)
        return dict(self.info)

    def urlopen(self, url):
        return io.BytesIO(self.subtitle_payload)

    def process_ie_result(self, info, download=True):
        if self.download_error:
            raise yt_dlp.utils.DownloadError(self.download_error)
        path = self.opts["outtmpl"].replace("%(ext)s", "m4a")
        Path(path).write_bytes(b"audio")
        return {"requested_downloads": [{"filepath": path}]}


@pytest.fixture(autouse=True)
def fake_ydl(monkeypatch):
    FakeYDL.info = {}
    FakeYDL.extract_error = None
    FakeYDL.download_error = None
    FakeYDL.warnings = []
    FakeYDL.subtitle_payload = VTT.encode()
    monkeypatch.setattr(fetch.yt_dlp, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(fetch.audio, "ffmpeg_dir", lambda: None)
    return FakeYDL


def video_info(**extra):
    base = {
        "id": "abc",
        "title": "Ma vidéo",
        "uploader": "auteur",
        "duration": 95,
        "description": "Légende du post #tag",
        "webpage_url": "https://www.instagram.com/reel/abc/",
        "formats": [{"format_id": "audio"}],
    }
    base.update(extra)
    return base


def test_subtitles_shortcut_skips_download(tmp_path, settings):
    FakeYDL.info = video_info(language="fr", subtitles={"fr": [{"ext": "vtt", "url": "https://subs"}]})
    result = fetch.fetch_source(Source("https://youtu.be/abc", "youtube"), str(tmp_path), settings)
    assert result.subtitles_text == "Bonjour tout le monde"
    assert result.language == "fr"
    assert result.audio_path is None
    assert result.title == "Ma vidéo" and result.author == "auteur"


def test_audio_download_when_no_subtitles(tmp_path, settings):
    FakeYDL.info = video_info()
    result = fetch.fetch_source(Source("https://www.instagram.com/reel/abc/", "instagram"), str(tmp_path), settings)
    assert result.audio_path and os.path.isfile(result.audio_path)
    assert result.caption == "Légende du post #tag"
    assert FakeYDL.last_opts["format"] == "bestaudio/best"


def test_empty_subtitles_fall_back_to_audio(tmp_path, settings):
    FakeYDL.info = video_info(subtitles={"en": [{"ext": "vtt", "url": "https://subs"}]})
    FakeYDL.subtitle_payload = b"WEBVTT\n\n"
    result = fetch.fetch_source(Source("https://youtu.be/abc", "youtube"), str(tmp_path), settings)
    assert result.subtitles_text is None
    assert result.audio_path


def test_carousel_uses_first_entry_with_media(tmp_path, settings):
    FakeYDL.info = {
        "_type": "playlist",
        "title": "Carrousel",
        "description": "Texte du carrousel",
        "entries": [{"id": "img", "title": "image"}, video_info(title="clip", description=None)],
    }
    result = fetch.fetch_source(Source("https://www.instagram.com/p/abc/", "instagram"), str(tmp_path), settings)
    assert result.title == "clip"
    assert result.caption == "Texte du carrousel"
    assert result.audio_path


def test_post_without_media_returns_its_text(tmp_path, settings):
    FakeYDL.info = video_info(formats=[], description="Le texte du tweet")
    result = fetch.fetch_source(Source("https://x.com/u/status/1", "x"), str(tmp_path), settings)
    assert result.post_text == "Le texte du tweet"
    assert result.audio_path is None


def test_too_long_without_subtitles(tmp_path, settings):
    FakeYDL.info = video_info(duration=3 * 3600)
    with pytest.raises(UserError, match="trop longue"):
        fetch.fetch_source(Source("https://youtu.be/abc", "youtube"), str(tmp_path), settings)


def test_long_video_with_subtitles_is_fine(tmp_path, settings):
    FakeYDL.info = video_info(duration=3 * 3600, automatic_captions={"en-orig": [{"ext": "vtt", "url": "u"}]})
    result = fetch.fetch_source(Source("https://youtu.be/abc", "youtube"), str(tmp_path), settings)
    assert result.subtitles_text and result.subtitles_auto


def test_login_wall_gives_actionable_message(tmp_path, settings, monkeypatch):
    FakeYDL.extract_error = "ERROR: [Instagram] abc: Requested content is not available, rate-limit reached or login required"
    monkeypatch.setattr(fetch, "instagram_embed_media", lambda url, workdir: None)
    with pytest.raises(UserError, match="Télécharge la vidéo"):
        fetch.fetch_source(Source("https://www.instagram.com/reel/abc/", "instagram"), str(tmp_path), settings)


def test_instagram_embed_fallback(tmp_path, settings, monkeypatch):
    FakeYDL.extract_error = "ERROR: [Instagram] abc: login required"
    media = tmp_path / "abc.mp4"
    media.write_bytes(b"video")
    monkeypatch.setattr(fetch, "instagram_embed_media", lambda url, workdir: str(media))
    result = fetch.fetch_source(Source("https://www.instagram.com/reel/abc/", "instagram"), str(tmp_path), settings)
    assert result.audio_path == str(media)


def test_tweet_without_video_uses_post_text(tmp_path, settings, monkeypatch):
    FakeYDL.extract_error = "ERROR: [twitter] 1: No video could be found in this tweet"
    monkeypatch.setattr(fetch, "fetch_post_text", lambda source: ("Juste du texte", None, "Auteur"))
    result = fetch.fetch_source(Source("https://x.com/u/status/1", "x"), str(tmp_path), settings)
    assert result.post_text == "Juste du texte"
    assert result.author == "Auteur"


def test_blocked_youtube_is_handed_to_gemini_not_shown_as_post(tmp_path, settings):
    # On a datacenter IP YouTube returns the page (title, description) but no formats and no captions
    FakeYDL.warnings = ["[youtube] dQw4w9WgXcQ: Sign in to confirm you're not a bot"]
    FakeYDL.info = video_info(id="dQw4w9WgXcQ", formats=[], description="Liens de la chaîne",
                              webpage_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    source = Source("https://youtu.be/dQw4w9WgXcQ?si=abc", "youtube")
    result = fetch.fetch_source(source, str(tmp_path), settings)
    assert result.remote_video_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert result.post_text is None
    assert result.caption == "Liens de la chaîne"


def test_youtube_bot_check_error_is_handed_to_gemini(tmp_path, settings):
    FakeYDL.extract_error = "ERROR: [youtube] dQw4w9WgXcQ: Sign in to confirm you're not a bot. Use --cookies"
    result = fetch.fetch_source(Source("https://www.youtube.com/shorts/dQw4w9WgXcQ", "youtube"), str(tmp_path), settings)
    assert result.remote_video_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


def test_private_youtube_video_is_an_error(tmp_path, settings):
    FakeYDL.extract_error = "ERROR: [youtube] dQw4w9WgXcQ: Private video"
    with pytest.raises(UserError, match="bloque l'accès"):
        fetch.fetch_source(Source("https://youtu.be/dQw4w9WgXcQ", "youtube"), str(tmp_path), settings)


def test_video_site_without_formats_is_not_a_text_post(tmp_path, settings):
    FakeYDL.info = video_info(formats=[], description="Description de la vidéo")
    with pytest.raises(UserError):
        fetch.fetch_source(Source("https://vimeo.com/123", "vimeo"), str(tmp_path), settings)


@pytest.mark.parametrize(
    "url, video_id, expected",
    [
        ("https://youtu.be/dQw4w9WgXcQ?si=x", None, "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?feature=share&v=dQw4w9WgXcQ", None, "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        ("https://www.youtube.com/live/dQw4w9WgXcQ", None, "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        ("https://www.youtube.com/@chaine", "dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        ("https://www.youtube.com/@chaine", None, None),
    ],
)
def test_youtube_watch_url(url, video_id, expected):
    assert fetch.youtube_watch_url(url, video_id) == expected


def test_cookie_file_from_instagram_sessionid(tmp_path, settings):
    settings.instagram_cookies = "sessionid=abc123"
    path = fetch.cookie_file(settings, str(tmp_path), "instagram")
    content = Path(path).read_text()
    assert content.startswith("# Netscape") and "\tsessionid\tabc123" in content
    assert fetch.cookie_file(settings, str(tmp_path), "youtube") is None


def test_cookie_file_is_copied(tmp_path, settings):
    original = tmp_path / "secret-cookies.txt"
    original.write_text("# Netscape HTTP Cookie File\n")
    settings.cookies_file = str(original)
    work = tmp_path / "work"
    work.mkdir()
    path = fetch.cookie_file(settings, str(work), "youtube")
    assert path != str(original) and Path(path).read_text() == original.read_text()


@pytest.mark.parametrize(
    "message, expected",
    [
        ("ERROR: [youtube] x: Sign in to confirm you're not a bot", "connexion"),
        ("ERROR: Unsupported URL: https://example.org", "pas pris en charge"),
        ("ERROR: [tiktok] x: HTTP Error 404: Not Found", "introuvable"),
        ("ERROR: something odd", "Impossible de récupérer"),
    ],
)
def test_friendly_error(message, expected):
    assert expected in fetch.friendly_error(message)


def test_meta_tags_parsing():
    page = '<meta content="Titre &amp; co" property="og:title"><meta property="og:description" content="Le texte">'
    assert fetch._meta(page, "og:description") == "Le texte"
    assert fetch._meta(page, "og:title") == "Titre & co"


def _record_cookies(monkeypatch, refuse_visitor):
    tries = []
    original = FakeYDL.extract_info

    def extract_info(self, url, download=False):
        tries.append("cookiefile" in self.opts)
        if "cookiefile" in self.opts or refuse_visitor is False:
            return original(self, url, download)
        raise yt_dlp.utils.DownloadError("ERROR: [Instagram] abc: login required")

    monkeypatch.setattr(FakeYDL, "extract_info", extract_info)
    monkeypatch.setattr(fetch, "instagram_embed_media", lambda url, workdir: None)
    return tries


def test_instagram_is_read_without_the_cookie(tmp_path, settings, monkeypatch):
    settings.instagram_cookies = "abc123"
    FakeYDL.info = video_info()
    tries = _record_cookies(monkeypatch, refuse_visitor=False)
    result = fetch.fetch_source(Source("https://www.instagram.com/reel/abc/", "instagram"), str(tmp_path), settings)
    assert result.audio_path and tries == [False]


def test_instagram_uses_the_cookie_when_a_visitor_is_refused(tmp_path, settings, monkeypatch):
    settings.instagram_cookies = "abc123"
    FakeYDL.info = video_info()
    tries = _record_cookies(monkeypatch, refuse_visitor=True)
    result = fetch.fetch_source(Source("https://www.instagram.com/reel/abc/", "instagram"), str(tmp_path), settings)
    assert result.audio_path and tries == [False, True]


def test_expired_instagram_cookie_keeps_the_first_error(tmp_path, settings, monkeypatch):
    settings.instagram_cookies = "abc123"
    FakeYDL.extract_error = "ERROR: [Instagram] abc: Failed to parse JSON"
    tries = _record_cookies(monkeypatch, refuse_visitor=True)
    with pytest.raises(UserError, match="sans connexion"):
        fetch.fetch_source(Source("https://www.instagram.com/reel/abc/", "instagram"), str(tmp_path), settings)
    assert tries == [False, True]
