"""The "to transcribe" list: reels sent from the iPhone, kept as issues of a GitHub repository.

The iPhone Shortcut opens an issue in ``INBOX_REPO`` whose title is the shared link (one call
to GitHub, about a second, nothing to wake up). ``python -m app.batch --inbox`` reads the open
issues, transcribes their reels, and closes the issues of the reels that are done.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import re
import shutil
import subprocess
from typing import Any, Optional

import httpx

from app.config import Settings
from app.errors import UserError
from app.instagram_export import POST_RE, SavedPost, canonical_url

API = "https://api.github.com"
FROM_PHONE = "envoyé depuis le téléphone"
# The iPhone share sheet gives short links (instagram.com/share/<id>) that redirect to the post
SHARE_RE = re.compile(r"https?://(?:www\.)?instagram\.com/share/(?:(?:p|reel|reels|tv)/)?[A-Za-z0-9_-]+/?", re.I)
Resolver = Callable[[str], str]


def resolve_share_link(url: str) -> str:
    """Where an Instagram share link points (one request to instagram.com, redirect not followed)."""
    try:
        resp = httpx.get(url, follow_redirects=False, timeout=15,
                         headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"})
    except httpx.HTTPError:
        return url
    return resp.headers.get("location", url) if resp.is_redirect else url


def find_post_link(text: str) -> Optional[tuple[str, str]]:
    """(canonical url, shortcode) of the first Instagram post link in ``text``."""
    match = POST_RE.search(text or "")
    if not match:
        return None
    return canonical_url(match.group(1), match.group(2)), match.group(2)


def _token(settings: Settings) -> str:
    if settings.github_token.strip():
        return settings.github_token.strip()
    gh = shutil.which("gh")  # on the PC, the GitHub CLI is already signed in
    if gh:
        result = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=20)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    raise UserError("Pas d'accès GitHub : connecte la commande gh (gh auth login) ou remplis GITHUB_TOKEN.")


def _client(settings: Settings) -> httpx.Client:
    return httpx.Client(
        base_url=API,
        timeout=20,
        headers={
            "Authorization": f"Bearer {_token(settings)}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )


def _check(resp: httpx.Response, what: str) -> None:
    if resp.status_code == 404:
        raise UserError(f"Repo GitHub introuvable pour {what} : vérifie INBOX_REPO.")
    if resp.status_code >= 400:
        raise UserError(f"GitHub refuse {what} ({resp.status_code}).")


def _open_issues(client: httpx.Client, repo: str) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for page in range(1, 21):
        resp = client.get(f"/repos/{repo}/issues", params={"state": "open", "per_page": 100, "page": page})
        _check(resp, "la lecture de la liste")
        batch = [item for item in resp.json() if "pull_request" not in item]
        issues.extend(batch)
        if len(resp.json()) < 100:
            break
    return issues


def parse_issues(
    issues: list[dict[str, Any]], resolve: Resolver = resolve_share_link
) -> tuple[list[SavedPost], dict[str, list[int]]]:
    """The posts the issues point to, and the issue numbers of each post (it may be sent twice)."""
    posts: dict[str, SavedPost] = {}
    numbers: dict[str, list[int]] = {}
    for issue in issues:
        text = f"{issue.get('title') or ''} {issue.get('body') or ''}"
        found = find_post_link(text)
        if not found:
            share = SHARE_RE.search(text)
            found = find_post_link(resolve(share.group(0))) if share else None
        if not found:
            continue
        url, code = found
        numbers.setdefault(code, []).append(issue["number"])
        if code in posts:
            continue
        saved_at = None
        try:
            saved_at = int(datetime.fromisoformat(str(issue.get("created_at", "")).replace("Z", "+00:00")).timestamp())
        except ValueError:
            pass
        posts[code] = SavedPost(code, url, saved_at=saved_at, collections=[FROM_PHONE])
    ordered = sorted(posts.values(), key=lambda post: post.saved_at or 0, reverse=True)
    return ordered, numbers


def read_inbox(settings: Settings) -> tuple[list[SavedPost], dict[str, list[int]]]:
    with _client(settings) as client:
        return parse_issues(_open_issues(client, settings.inbox_repo))


def close_done(settings: Settings, numbers: dict[str, list[int]], done: set[str]) -> int:
    """Close the issues of the posts that are transcribed. Returns how many were closed."""
    closed = 0
    with _client(settings) as client:
        for code in sorted(done & numbers.keys()):
            for number in numbers[code]:
                resp = client.patch(f"/repos/{settings.inbox_repo}/issues/{number}",
                                    json={"state": "closed", "state_reason": "completed"})
                _check(resp, "la fermeture d'un ticket")
                closed += 1
    return closed
