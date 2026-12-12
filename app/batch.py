"""Transcribe every post of an Instagram "saved" export into one Markdown file each.

Run it from the project folder, with GROQ_API_KEY / GEMINI_API_KEY and INSTAGRAM_COOKIES in .env:

    python -m app.batch exports/instagram.zip --list      # what the export holds, nothing downloaded
    python -m app.batch exports/instagram.zip --themes    # how many posts per theme
    python -m app.batch exports/instagram.zip --only ia-code,cybersecurite   # only these themes
    python -m app.batch --inbox                           # the links sent from the phone
    python -m app.batch exports/instagram.zip --limit 3   # a try on three posts
    python -m app.batch exports/instagram.zip             # everything; run it again to resume

Writes into --out (default ``transcripts``): ``reels/<date>_<code>.md``, ``index.md``,
``README.md`` and ``state.json`` (what is done or failed, so a new run only does the rest).
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import date
import json
import logging
import os
from pathlib import Path
import random
import re
import sys
from typing import Any, Optional

from app.config import Settings, get_settings
from app.errors import UserError
from app.inbox import close_done, read_inbox
from app.instagram_export import ExportError, SavedPost, read_export
from app.pipeline import NO_SPEECH, run_url
from app.sources import parse_source
from app.themes import LABELS, OTHER, THEMES, by_theme, classify

MAX_ATTEMPTS = 3              # a post that failed this many times is left aside
MAX_CONSECUTIVE_FAILURES = 5  # Instagram blocking, expired cookie or daily quota: stop and resume later
PREVIEW_CHARS = 90
STATE_FILE = "state.json"
MONTHS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
          "septembre", "octobre", "novembre", "décembre")
METHODS = {
    "subtitles": "sous-titres de la vidéo",
    "whisper": "transcrit par Whisper",
    "gemini": "transcrit par Gemini",
    "post_text": "pas de vidéo",
}

Transcriber = Callable[[SavedPost, Settings], Awaitable[dict[str, Any]]]
Sleeper = Callable[[float], Awaitable[None]]
Logger = Callable[[str], None]


async def transcribe_post(post: SavedPost, settings: Settings) -> dict[str, Any]:
    source = await asyncio.to_thread(parse_source, post.url)
    return await run_url(source, settings)


# --------------------------------------------------------------------------- state


def load_state(path: Path) -> dict[str, Any]:
    if path.is_file():
        state = json.loads(path.read_text(encoding="utf-8"))
        state.setdefault("posts", {})
        return state
    return {"version": 1, "posts": {}}


def save_state(path: Path, state: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def needs_work(entry: Optional[dict[str, Any]], out_dir: Path) -> bool:
    if not entry:
        return True
    if entry.get("status") == "done":
        return not (out_dir / entry.get("file", "")).is_file()
    return entry.get("attempts", 0) < MAX_ATTEMPTS


# --------------------------------------------------------------------------- markdown


def french_date(iso: Optional[str]) -> Optional[str]:
    if not iso:
        return None
    day = date.fromisoformat(iso)
    return f"{'1er' if day.day == 1 else day.day} {MONTHS[day.month - 1]} {day.year}"


def preview(text: str) -> str:
    flat = re.sub(r"\s+", " ", text or "").strip()
    if len(flat) > PREVIEW_CHARS:
        flat = flat[:PREVIEW_CHARS].rsplit(" ", 1)[0] + "…"
    return flat


def _yaml(value: Any) -> str:
    """JSON scalars and lists are valid YAML, and quoting every string keeps odd captions safe."""
    return json.dumps(value, ensure_ascii=False)


def render_post(post: SavedPost, result: dict[str, Any], today: str) -> str:
    source = result.get("source") or {}
    author = post.author or source.get("author")
    method = result.get("method")
    transcript = (result.get("transcript") or "").strip()
    caption = (result.get("caption") or post.caption or "").strip()
    if method == "post_text":  # a photo or carousel: the only text is the caption
        caption, transcript = transcript, ""

    front = {
        "shortcode": post.shortcode,
        "url": post.url,
        "author": author,
        "saved_at": post.saved_date,
        "collections": post.collections,
        "theme": classify(post if post.caption else replace(post, caption=caption)),
        "hashtags": post.hashtags,
        "duration_s": source.get("duration"),
        "language": result.get("language"),
        "method": method,
        "transcribed_at": today,
    }
    saved = french_date(post.saved_date)
    heading = f"@{author}" if author else "Post Instagram"
    if saved:
        heading += f", enregistré le {saved}"

    if transcript:
        spoken = transcript
    elif method == "post_text":
        spoken = "_Pas de vidéo dans ce post._"
    else:
        spoken = f"_{result.get('notice') or NO_SPEECH}_"

    lines = ["---", *(f"{key}: {_yaml(value)}" for key, value in front.items()), "---", "",
             f"# {heading}", "", f"Lien : {post.url}", "",
             "## Légende", "", caption or "_Pas de légende._", "",
             "## Transcript", "", spoken, ""]
    return "\n".join(lines)


def _cell(text: Optional[str]) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def render_index(entries: dict[str, dict[str, Any]], today: str) -> str:
    done = sorted((e for e in entries.values() if e.get("status") == "done"),
                  key=lambda e: e.get("saved_at") or "", reverse=True)
    failed = sorted(((code, e) for code, e in entries.items() if e.get("status") == "error"),
                    key=lambda item: item[1].get("saved_at") or "", reverse=True)
    lines = ["# Reels enregistrés", "",
             f"{len(done)} posts transcrits, {len(failed)} en échec. Mis à jour le {today}.", ""]
    if done:
        lines += ["| Enregistré le | Auteur | Début | Fichier |", "|---|---|---|---|"]
        for e in done:
            author = f"@{e['author']}" if e.get("author") else ""
            name = Path(e["file"]).name
            lines.append(f"| {e.get('saved_at') or ''} | {_cell(author)} | {_cell(e.get('preview'))} | [{name}]({e['file']}) |")
        lines.append("")
    if failed:
        lines += ["## En échec", "",
                  f"Réessayés à chaque lancement, {MAX_ATTEMPTS} fois au plus.", "",
                  "| Enregistré le | Lien | Essais | Erreur |", "|---|---|---|---|"]
        for code, e in failed:
            lines.append(f"| {e.get('saved_at') or ''} | {e.get('url') or code} | {e.get('attempts', 0)} | {_cell(e.get('error'))} |")
        lines.append("")
    return "\n".join(lines)


README = """# Reels enregistrés sur Instagram, transcrits

Chaque post enregistré sur Instagram a son fichier dans `reels/`, nommé `<date d'enregistrement>_<code du post>.md`.
`index.md` liste tous les posts, du plus récent au plus ancien, avec le début de chaque transcript.

## Un fichier

L'en-tête YAML donne :

- `shortcode` : le code du post Instagram ; `url` : le lien du post
- `author` : le compte qui a publié le post
- `saved_at` : le jour où il a été enregistré ; `collections` : les collections Instagram où il est rangé
- `theme` : le thème deviné d'après la légende et les hashtags ; `hashtags` : les hashtags du post
- `duration_s` : la durée de la vidéo en secondes ; `language` : la langue parlée
- `method` : d'où vient le texte (`subtitles` sous-titres de la vidéo, `whisper` ou `gemini` transcription
  automatique, `post_text` pas de vidéo : seule la légende existe)
- `transcribed_at` : le jour de la transcription

Puis deux sections : **Légende** (le texte publié avec le post) et **Transcript** (ce qui est dit dans la vidéo,
mot à mot, dans sa langue d'origine, sans résumé).

`state.json` sert à reprendre le travail : posts faits, posts en échec et leur erreur.

Généré par `python -m app.batch` (repo Reels-fact-checker).
"""


# --------------------------------------------------------------------------- the run


@dataclass
class RunSummary:
    found: int = 0
    done: int = 0       # transcribed during this run
    failed: int = 0     # failed during this run
    skipped: int = 0    # already done, or failed too many times
    stopped: Optional[str] = None  # last error when the safety stop kicked in


def _file_for(post: SavedPost, entries: dict[str, dict[str, Any]]) -> str:
    own = entries.get(post.shortcode, {}).get("file")
    if own:
        return own
    taken = {e["file"].lower() for code, e in entries.items() if code != post.shortcode and e.get("file")}
    stem = f"{post.saved_date or 'sans-date'}_{post.shortcode}"
    name, n = f"reels/{stem}.md", 2
    while name.lower() in taken:  # Windows file names ignore case, shortcodes do not
        name, n = f"reels/{stem}_{n}.md", n + 1
    return name


async def run_batch(
    posts: list[SavedPost],
    out_dir: Path,
    settings: Settings,
    *,
    transcriber: Transcriber = transcribe_post,
    delay: float = 6.0,
    limit: Optional[int] = None,
    sleep: Sleeper = asyncio.sleep,
    log: Logger = print,
    today: Optional[str] = None,
) -> RunSummary:
    today = today or date.today().isoformat()
    (out_dir / "reels").mkdir(parents=True, exist_ok=True)
    state_path = out_dir / STATE_FILE
    state = load_state(state_path)
    entries: dict[str, dict[str, Any]] = state["posts"]

    todo = [post for post in posts if needs_work(entries.get(post.shortcode), out_dir)]
    summary = RunSummary(found=len(posts), skipped=len(posts) - len(todo))
    if limit is not None:
        todo = todo[:max(0, limit)]
    streak: list[str] = []

    try:
        for index, post in enumerate(todo, 1):
            if index > 1 and delay > 0:
                await sleep(delay + random.uniform(0, delay / 2))
            entry = entries.setdefault(post.shortcode, {})
            entry.update(url=post.url, saved_at=post.saved_date)
            prefix = f"[{index}/{len(todo)}] {post.shortcode}"
            try:
                result = await transcriber(post, settings)
            except Exception as exc:  # noqa: BLE001 - one bad post must not stop the others
                message = str(exc) if isinstance(exc, UserError) else f"{type(exc).__name__}: {exc}"
                entry.update(status="error", error=message, attempts=entry.get("attempts", 0) + 1, updated_at=today)
                summary.failed += 1
                streak.append(post.shortcode)
                log(f"{prefix} échec : {message}")
                if len(streak) >= MAX_CONSECUTIVE_FAILURES:
                    for code in streak:  # a blocked run must not use up the retries of these posts
                        entries[code]["attempts"] = max(0, entries[code]["attempts"] - 1)
                    summary.stopped = message
                    save_state(state_path, state)
                    break
            else:
                streak.clear()
                file = _file_for(post, entries)
                (out_dir / file).write_text(render_post(post, result, today), encoding="utf-8")
                source = result.get("source") or {}
                text = result.get("transcript") or result.get("caption") or ""
                entry.update(status="done", error=None, file=file, author=post.author or source.get("author"),
                             preview=preview(text), method=result.get("method"), updated_at=today)
                summary.done += 1
                duration = f", {source['duration']} s" if source.get("duration") else ""
                log(f"{prefix} ok ({result.get('method')}{duration})")
            save_state(state_path, state)
    finally:
        save_state(state_path, state)
        (out_dir / "index.md").write_text(render_index(entries, today), encoding="utf-8")
        (out_dir / "README.md").write_text(README, encoding="utf-8")
    return summary


# --------------------------------------------------------------------------- command line


def clean_leftovers(max_age_s: float = 3600) -> int:
    """Delete media folders left by a run that was killed (each reel normally cleans up its own)."""
    import shutil
    import tempfile
    import time

    removed = 0
    for folder in Path(tempfile.gettempdir()).glob("transcript-*"):
        try:
            if folder.is_dir() and time.time() - folder.stat().st_mtime > max_age_s:
                shutil.rmtree(folder, ignore_errors=True)
                removed += 1
        except OSError:
            pass
    return removed


def _print_list(posts: list[SavedPost]) -> None:
    reels = sum(1 for post in posts if "/reel/" in post.url)
    print(f"{len(posts)} posts enregistrés trouvés ({reels} reels, {len(posts) - reels} autres posts).")
    for post in posts:
        where = f"  [{', '.join(post.collections)}]" if post.collections else ""
        author = f"@{post.author}" if post.author else "?"
        print(f"{post.saved_date or 'sans date'}  {author:<24} {post.url}{where}")


def _print_themes(posts: list[SavedPost]) -> None:
    groups = by_theme(posts)
    print(f"{len(posts)} posts enregistrés, classés d'après leur légende, leurs hashtags et leur auteur :")
    for theme, items in sorted(groups.items(), key=lambda item: -len(item[1])):
        print(f"{len(items):6}  {theme:<16} {LABELS[theme]}")
    print("Pour n'en garder que certains : --only ia-code,cybersecurite")


def _parse_only(value: str) -> list[str]:
    themes = [part.strip() for part in value.split(",") if part.strip()]
    unknown = [theme for theme in themes if theme not in THEMES and theme != OTHER]
    if unknown:
        raise argparse.ArgumentTypeError(
            f"thème inconnu : {', '.join(unknown)}. Thèmes possibles : {', '.join([*THEMES, OTHER])}")
    return themes


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # an emoji in a name must not crash a Windows console
    parser = argparse.ArgumentParser(
        prog="python -m app.batch",
        description="Transcrit tous les posts d'un export Instagram « Enregistrements » en fichiers Markdown.",
    )
    parser.add_argument("export", nargs="?", help="le .zip de l'export Instagram, son dossier dézippé ou saved_posts.json")
    parser.add_argument("--inbox", action="store_true",
                        help="ajoute les reels envoyés depuis l'iPhone (tickets ouverts du repo GitHub INBOX_REPO)")
    parser.add_argument("--out", default="transcripts", help="dossier de sortie (défaut : transcripts)")
    parser.add_argument("--list", action="store_true", help="affiche les posts trouvés sans rien télécharger")
    parser.add_argument("--limit", type=int, help="traite au plus N posts (pour un essai)")
    parser.add_argument("--themes", action="store_true", help="compte les posts par thème, sans rien télécharger")
    parser.add_argument("--only", type=_parse_only, metavar="THEME,THEME",
                        help="ne garde que ces thèmes (voir --themes), par exemple ia-code,cybersecurite")
    parser.add_argument("--delay", type=float, default=6.0,
                        help="pause en secondes entre deux posts, plus un peu de hasard (défaut : 6)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    if not args.export and not args.inbox:
        parser.error("donne le fichier de l'export, ou --inbox pour les liens envoyés depuis le téléphone")
    posts: list[SavedPost] = []
    issue_numbers: dict[str, list[int]] = {}
    if args.export:
        try:
            posts = read_export(Path(args.export))
        except ExportError as exc:
            print(exc, file=sys.stderr)
            return 1
        if args.themes:
            _print_themes(posts)
            return 0
        if args.only:
            posts = [post for post in posts if classify(post) in args.only]
            print(f"{len(posts)} posts gardés pour les thèmes : {', '.join(args.only)}.", flush=True)
    if args.inbox:
        try:
            sent, issue_numbers = read_inbox(get_settings())
        except UserError as exc:
            print(exc, file=sys.stderr)
            return 1
        known = {post.shortcode for post in posts}
        sent = [post for post in sent if post.shortcode not in known]
        print(f"{len(sent)} reels envoyés depuis le téléphone.", flush=True)
        posts = sorted([*posts, *sent], key=lambda post: post.saved_at or 0, reverse=True)
    if args.list:
        _print_list(posts)
        return 0

    settings = get_settings()
    if not (settings.groq_api_key.strip() or settings.gemini_api_key.strip()):
        print("Aucune clé de transcription : remplis GROQ_API_KEY ou GEMINI_API_KEY dans le fichier .env.", file=sys.stderr)
        return 1
    if not (settings.instagram_cookies.strip() or settings.cookies_file.strip()):
        print("Attention : pas de INSTAGRAM_COOKIES dans .env. Instagram demande souvent d'être connecté, "
              "beaucoup de posts risquent d'échouer.", file=sys.stderr)

    clean_leftovers()
    out_dir = Path(args.out)
    print(f"{len(posts)} posts dans l'export. Sortie : {out_dir.resolve()}", flush=True)
    summary = asyncio.run(run_batch(posts, out_dir, settings, delay=args.delay, limit=args.limit,
                                    log=lambda line: print(line, flush=True)))
    if issue_numbers:
        done = {code for code, entry in load_state(out_dir / STATE_FILE)["posts"].items() if entry.get("status") == "done"}
        try:
            closed = close_done(settings, issue_numbers, done)
            if closed:
                print(f"{closed} tickets fermés dans la liste du téléphone.")
        except UserError as exc:
            print(f"Attention : {exc}", file=sys.stderr)
    print(f"Terminé : {summary.done} transcrits, {summary.failed} en échec, {summary.skipped} déjà faits ou abandonnés.")
    if summary.stopped:
        print(f"Arrêt après {MAX_CONSECUTIVE_FAILURES} échecs d'affilée. Dernière erreur : {summary.stopped}\n"
              "Vérifie le cookie Instagram et les quotas, puis relance la même commande : elle reprend où elle en était.")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
