import pytest

from app.errors import UserError
from app.sources import detect_platform, extract_url, normalize_url, parse_source


@pytest.mark.parametrize(
    "url, platform",
    [
        ("https://www.instagram.com/reel/C9abc_12/", "instagram"),
        ("https://youtu.be/dQw4w9WgXcQ", "youtube"),
        ("https://www.youtube.com/shorts/abc123", "youtube"),
        ("https://m.youtube.com/watch?v=abc", "youtube"),
        ("https://vm.tiktok.com/ZMabc/", "tiktok"),
        ("https://www.facebook.com/watch/?v=123", "facebook"),
        ("https://fb.watch/abc/", "facebook"),
        ("https://x.com/user/status/123", "x"),
        ("https://twitter.com/user/status/123", "x"),
        ("https://www.threads.net/@user/post/abc", "threads"),
        ("https://www.reddit.com/r/videos/comments/abc/", "reddit"),
        ("https://example.org/video.mp4", "generic"),
        ("https://notinstagram.com/reel/abc", "generic"),
    ],
)
def test_detect_platform(url, platform):
    assert detect_platform(url) == platform


def test_extract_url_from_shared_text():
    shared = "Regarde ça 😂 https://www.instagram.com/reel/C9abc/?igsh=MTZ4 !"
    assert extract_url(shared) == "https://www.instagram.com/reel/C9abc/?igsh=MTZ4"
    assert extract_url("pas de lien ici") is None
    assert extract_url(None) is None


def test_normalize_strips_tracking_only():
    assert normalize_url("https://www.instagram.com/reel/C9abc/?igsh=MTZ4&utm_source=ig") == "https://www.instagram.com/reel/C9abc/"
    assert normalize_url("https://youtu.be/abc?si=XYZ&t=42") == "https://youtu.be/abc?t=42"
    assert normalize_url("https://www.youtube.com/watch?v=abc&feature=shared") == "https://www.youtube.com/watch?v=abc"
    assert normalize_url("https://x.com/u/status/1?s=46&t=abc") == "https://x.com/u/status/1"
    # On unknown sites, short parameters may matter: keep them
    assert normalize_url("https://example.org/watch?s=2&t=5") == "https://example.org/watch?s=2&t=5"


def test_parse_source_accepts_text_around_link():
    source = parse_source("  https://vm.tiktok.com/ZMabc/  ")
    assert source.platform == "tiktok"
    assert source.url == "https://vm.tiktok.com/ZMabc/"


@pytest.mark.parametrize(
    "text",
    [
        "pas un lien",
        "ftp://example.org/file",
        "http://localhost:8000/api",
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
        "http://10.1.2.3/",
        "http://intranet.example/video",
        "http://rebind.example/",
        "http://nodot/",
    ],
)
def test_parse_source_rejects(text):
    with pytest.raises(UserError):
        parse_source(text)
