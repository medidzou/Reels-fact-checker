import asyncio
import json

from app import batch
from app.errors import UserError
from app.instagram_export import SavedPost

TODAY = "2026-12-10"


def post(code, saved_at=1762128000, author="jawed", collections=None):  # 2025-11-03
    return SavedPost(code, f"https://www.instagram.com/reel/{code}/", author, saved_at, collections or [])


def result(text="Bonjour à tous.", method="whisper", caption="Ma légende", duration=38, author="jawed"):
    return {
        "transcript": text,
        "language": "fr",
        "method": method,
        "notice": None if text else "Aucune parole détectée dans ce média.",
        "source": {"platform": "instagram", "url": "u", "title": None, "author": author, "duration": duration},
        "caption": caption,
    }


class FakeTranscriber:
    """Answers per shortcode: a result dict, or an exception to raise."""

    def __init__(self, answers=None, default=None):
        self.answers = answers or {}
        self.default = default if default is not None else result()
        self.calls = []

    async def __call__(self, saved_post, settings):
        self.calls.append(saved_post.shortcode)
        answer = self.answers.get(saved_post.shortcode, self.default)
        if isinstance(answer, Exception):
            raise answer
        return answer


async def no_sleep(_seconds):
    pass


def run(posts, out_dir, settings, transcriber, **kwargs):
    kwargs.setdefault("sleep", no_sleep)
    kwargs.setdefault("log", lambda line: None)
    return asyncio.run(batch.run_batch(posts, out_dir, settings, transcriber=transcriber, today=TODAY, **kwargs))


def state(out_dir):
    return json.loads((out_dir / "state.json").read_text(encoding="utf-8"))["posts"]


def test_writes_one_markdown_file_per_post(tmp_path, settings):
    summary = run([post("AbcReel1", collections=["Recettes"])], tmp_path, settings, FakeTranscriber())
    assert (summary.done, summary.failed, summary.stopped) == (1, 0, None)

    text = (tmp_path / "reels" / "2025-11-03_AbcReel1.md").read_text(encoding="utf-8")
    assert text.startswith("---\nshortcode: \"AbcReel1\"\nurl: \"https://www.instagram.com/reel/AbcReel1/\"\n")
    assert 'collections: ["Recettes"]' in text
    assert "duration_s: 38" in text
    assert 'method: "whisper"' in text
    assert "# @jawed, enregistré le 3 novembre 2025" in text
    assert "## Légende\n\nMa légende\n" in text
    assert "## Transcript\n\nBonjour à tous.\n" in text

    index = (tmp_path / "index.md").read_text(encoding="utf-8")
    assert "1 posts transcrits, 0 en échec. Mis à jour le 2026-12-10." in index
    assert "| 2025-11-03 | @jawed | Bonjour à tous. | [2025-11-03_AbcReel1.md](reels/2025-11-03_AbcReel1.md) |" in index
    assert (tmp_path / "README.md").is_file()
    assert state(tmp_path)["AbcReel1"]["status"] == "done"


def test_photo_post_keeps_the_caption(tmp_path, settings):
    fake = FakeTranscriber(default=result(text="Texte de la photo", method="post_text", caption=None, duration=None))
    run([post("Photo001")], tmp_path, settings, fake)
    text = (tmp_path / "reels" / "2025-11-03_Photo001.md").read_text(encoding="utf-8")
    assert "## Légende\n\nTexte de la photo\n" in text
    assert "## Transcript\n\n_Pas de vidéo dans ce post._" in text


def test_no_speech_is_said(tmp_path, settings):
    run([post("Silent01")], tmp_path, settings, FakeTranscriber(default=result(text="", caption=None)))
    text = (tmp_path / "reels" / "2025-11-03_Silent01.md").read_text(encoding="utf-8")
    assert "_Aucune parole détectée dans ce média._" in text
    assert "_Pas de légende._" in text


def test_a_new_run_only_does_the_rest(tmp_path, settings):
    run([post("First001")], tmp_path, settings, FakeTranscriber())
    fake = FakeTranscriber()
    summary = run([post("Second02", saved_at=1765000000), post("First001")], tmp_path, settings, fake)
    assert fake.calls == ["Second02"]
    assert (summary.found, summary.done, summary.skipped) == (2, 1, 1)
    index = (tmp_path / "index.md").read_text(encoding="utf-8")
    assert index.index("Second02") < index.index("First001")  # newest first


def test_deleted_file_is_written_again(tmp_path, settings):
    run([post("First001")], tmp_path, settings, FakeTranscriber())
    (tmp_path / "reels" / "2025-11-03_First001.md").unlink()
    fake = FakeTranscriber()
    run([post("First001")], tmp_path, settings, fake)
    assert fake.calls == ["First001"]


def test_failures_are_recorded_and_retried(tmp_path, settings):
    failing = FakeTranscriber({"Broken01": UserError("Ce post est privé.")})
    summary = run([post("Broken01"), post("Fine0001")], tmp_path, settings, failing)
    assert (summary.done, summary.failed) == (1, 1)
    entry = state(tmp_path)["Broken01"]
    assert (entry["status"], entry["attempts"], entry["error"]) == ("error", 1, "Ce post est privé.")
    assert "Ce post est privé." in (tmp_path / "index.md").read_text(encoding="utf-8")

    fixed = FakeTranscriber()
    run([post("Broken01"), post("Fine0001")], tmp_path, settings, fixed)
    assert fixed.calls == ["Broken01"]
    assert state(tmp_path)["Broken01"]["status"] == "done"


def test_gives_up_after_max_attempts(tmp_path, settings):
    failing = FakeTranscriber({"Broken01": RuntimeError("boom")})
    for _ in range(batch.MAX_ATTEMPTS):
        run([post("Broken01")], tmp_path, settings, failing)
    assert state(tmp_path)["Broken01"]["attempts"] == batch.MAX_ATTEMPTS
    assert state(tmp_path)["Broken01"]["error"] == "RuntimeError: boom"
    summary = run([post("Broken01")], tmp_path, settings, failing)
    assert len(failing.calls) == batch.MAX_ATTEMPTS
    assert summary.skipped == 1


def test_stops_after_consecutive_failures_without_using_retries(tmp_path, settings):
    posts = [post(f"Post{i:04d}") for i in range(8)]
    blocked = FakeTranscriber(default=UserError("Instagram demande une connexion."))
    summary = run(posts, tmp_path, settings, blocked)
    assert summary.stopped == "Instagram demande une connexion."
    assert len(blocked.calls) == batch.MAX_CONSECUTIVE_FAILURES
    entries = state(tmp_path)
    assert all(entries[code]["attempts"] == 0 for code in blocked.calls)
    assert "Post0007" not in entries

    working = FakeTranscriber()
    run(posts, tmp_path, settings, working)
    assert len(working.calls) == 8


def test_limit_and_pause_between_posts(tmp_path, settings):
    pauses = []

    async def sleep(seconds):
        pauses.append(seconds)

    fake = FakeTranscriber()
    run([post(f"Post{i:04d}") for i in range(5)], tmp_path, settings, fake, limit=3, delay=4, sleep=sleep)
    assert len(fake.calls) == 3
    assert len(pauses) == 2 and all(4 <= p <= 6 for p in pauses)


def test_file_names_do_not_collide_on_windows(tmp_path, settings):
    run([post("SameCode"), post("samecode")], tmp_path, settings, FakeTranscriber())
    files = sorted(p.name for p in (tmp_path / "reels").iterdir())
    assert len(files) == 2


def test_preview_and_french_date():
    assert batch.preview("  un   deux\ntrois ") == "un deux trois"
    long = batch.preview("mot " * 50)
    assert long.endswith("…") and len(long) <= batch.PREVIEW_CHARS + 1
    assert batch.french_date("2026-03-01") == "1er mars 2026"
    assert batch.french_date(None) is None


def test_cli_list(tmp_path, capsys):
    export = tmp_path / "saved_posts.json"
    export.write_text(json.dumps({"saved_saved_media": [
        {"title": "jawed", "string_map_data": {"Saved on": {"href": "https://www.instagram.com/reel/AbcReel1/", "timestamp": 1762128000}}},
    ]}), encoding="utf-8")
    assert batch.main([str(export), "--list"]) == 0
    out = capsys.readouterr().out
    assert "1 posts enregistrés trouvés (1 reels, 0 autres posts)." in out
    assert "2025-11-03  @jawed" in out


def test_cli_reports_a_bad_export(tmp_path, capsys):
    assert batch.main([str(tmp_path / "missing.zip"), "--list"]) == 1
    assert "Introuvable" in capsys.readouterr().err


def test_cli_needs_a_transcription_key(tmp_path, capsys, monkeypatch):
    export = tmp_path / "saved_posts.json"
    export.write_text(json.dumps([{"timestamp": 1, "href": "https://www.instagram.com/reel/AbcReel1/"}]), encoding="utf-8")
    monkeypatch.setattr(batch, "get_settings", lambda: batch.Settings(_env_file=None, groq_api_key="", gemini_api_key=""))
    assert batch.main([str(export), "--out", str(tmp_path / "out")]) == 1
    assert "GROQ_API_KEY" in capsys.readouterr().err


def test_transcribe_post_goes_through_the_pipeline(monkeypatch, settings):
    seen = {}

    async def fake_run_url(source, settings):
        seen["source"] = source
        return result()

    monkeypatch.setattr(batch, "run_url", fake_run_url)
    asyncio.run(batch.transcribe_post(post("AbcReel1"), settings))
    assert seen["source"].url == "https://www.instagram.com/reel/AbcReel1/"
    assert seen["source"].platform == "instagram"


def test_clean_leftovers_removes_only_old_media_folders(tmp_path, monkeypatch):
    import os
    import tempfile
    import time

    from app.batch import clean_leftovers

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    old, fresh, other = tmp_path / "transcript-old", tmp_path / "transcript-new", tmp_path / "keep-me"
    for folder in (old, fresh, other):
        folder.mkdir()
        (folder / "audio.m4a").write_bytes(b"x")
    past = time.time() - 7200
    os.utime(old, (past, past))
    os.utime(other, (past, past))
    assert clean_leftovers() == 1
    assert not old.exists() and fresh.exists() and other.exists()
