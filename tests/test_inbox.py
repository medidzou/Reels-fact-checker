import json

import httpx
import pytest

from app import batch, inbox

REEL = "https://www.instagram.com/reel/DgwJk9zvRnI/?igsh=abc"


def issue(number, title, created="2026-12-11T19:00:00Z", body=None, pr=False):
    item = {"number": number, "title": title, "body": body, "created_at": created}
    if pr:
        item["pull_request"] = {}
    return item


class FakeGitHub:
    def __init__(self, issues):
        self.issues, self.closed = issues, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=self.issues)
        assert request.method == "PATCH" and json.loads(request.content)["state"] == "closed"
        self.closed.append(int(request.url.path.rsplit("/", 1)[1]))
        return httpx.Response(200, json={})


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub([])

    def client(_settings):
        return httpx.Client(base_url=inbox.API, transport=httpx.MockTransport(fake.handler))

    monkeypatch.setattr(inbox, "_client", client)
    return fake


def test_parse_issues_keeps_instagram_links_once():
    posts, numbers = inbox.parse_issues([
        issue(1, REEL),
        issue(2, "Regarde https://www.instagram.com/p/Cabcde1/", created="2026-12-12T08:00:00Z"),
        issue(3, "note sans lien"),
        issue(4, "https://www.instagram.com/reel/DgwJk9zvRnI/"),
    ])
    assert [p.shortcode for p in posts] == ["Cabcde1", "DgwJk9zvRnI"]
    assert posts[1].url == "https://www.instagram.com/reel/DgwJk9zvRnI/"
    assert posts[1].saved_date == "2026-12-11" and posts[1].collections == [inbox.FROM_PHONE]
    assert numbers == {"DgwJk9zvRnI": [1, 4], "Cabcde1": [2]}


def test_link_in_body_counts():
    posts, _ = inbox.parse_issues([issue(1, "Transcript", body=REEL)])
    assert posts[0].shortcode == "DgwJk9zvRnI"


def test_read_inbox_skips_pull_requests(github, settings):
    github.issues = [issue(1, REEL), issue(2, "https://www.instagram.com/reel/ZZZZZ1/", pr=True)]
    posts, numbers = inbox.read_inbox(settings)
    assert [p.shortcode for p in posts] == ["DgwJk9zvRnI"] and numbers == {"DgwJk9zvRnI": [1]}


def test_close_done_closes_only_transcribed(github, settings):
    closed = inbox.close_done(settings, {"A1111": [1, 4], "B2222": [2]}, {"A1111"})
    assert closed == 2 and github.closed == [1, 4]


def test_batch_inbox_transcribes_and_closes(github, settings, tmp_path, monkeypatch):
    github.issues = [issue(7, REEL)]
    settings.groq_api_key = "x"
    monkeypatch.setattr(batch, "get_settings", lambda: settings)

    async def fake_transcribe(post, s):
        return {"transcript": "Bonjour", "method": "whisper", "source": {"author": "hassan"}, "caption": "c"}

    monkeypatch.setattr(batch, "transcribe_post", fake_transcribe)
    real_run = batch.run_batch

    async def run(posts, out, s, **kw):
        kw["transcriber"] = fake_transcribe
        kw["delay"] = 0
        return await real_run(posts, out, s, **kw)

    monkeypatch.setattr(batch, "run_batch", run)
    assert batch.main(["--inbox", "--out", str(tmp_path)]) == 0
    assert github.closed == [7]
    assert list((tmp_path / "reels").glob("*DgwJk9zvRnI.md"))


def test_batch_needs_export_or_inbox(capsys):
    with pytest.raises(SystemExit):
        batch.main([])


def test_share_links_are_resolved():
    seen = []

    def resolve(url):
        seen.append(url)
        return "https://www.instagram.com/reel/DgynkLsxSOI/?cnvx=abc"

    posts, numbers = inbox.parse_issues([issue(1, "https://www.instagram.com/share/_wp3BhFbF")], resolve)
    assert seen == ["https://www.instagram.com/share/_wp3BhFbF"]
    assert posts[0].url == "https://www.instagram.com/reel/DgynkLsxSOI/" and numbers == {"DgynkLsxSOI": [1]}


def test_share_link_that_does_not_resolve_is_skipped():
    posts, _ = inbox.parse_issues([issue(1, "https://www.instagram.com/share/xyz")], lambda url: url)
    assert posts == []
