"""Read the posts saved on Instagram from the official data export ("Download your information").

The export is a .zip with ``.../saved/saved_posts.json`` (every saved post) and, when the
account uses them, ``saved_collections.json`` (the collections the posts are filed in).
Instagram changes the JSON layout from time to time, so instead of following one schema we
take each record of the file and pull out the post links, the first timestamp and the author.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import zipfile
from typing import Any, Optional

SAVED_POSTS = "saved_posts.json"
SAVED_COLLECTIONS = "saved_collections.json"

POST_RE = re.compile(r"https?://(?:www\.)?instagram\.com/(?:[A-Za-z0-9_.]+/)?(p|reels?|tv)/([A-Za-z0-9_-]{5,})", re.I)
AUTHOR_LABELS = {"username", "author", "owner", "nom d'utilisateur", "auteur", "nom de profil", "profile name"}
CAPTION_LABELS = {"légende", "caption"}
OWNER_TITLES = {"propriétaire", "owner"}
HASHTAG_TITLES = {"hashtags"}
NAME_LABELS = {"name", "nom", "collection"}


class ExportError(Exception):
    """The export cannot be read (French message, shown as is)."""


@dataclass
class SavedPost:
    shortcode: str
    url: str
    author: Optional[str] = None
    saved_at: Optional[int] = None  # unix seconds
    collections: list[str] = field(default_factory=list)
    caption: Optional[str] = None
    hashtags: list[str] = field(default_factory=list)

    @property
    def saved_date(self) -> Optional[str]:
        if not self.saved_at:
            return None
        return datetime.fromtimestamp(self.saved_at, tz=timezone.utc).date().isoformat()


def fix_text(value: str) -> str:
    """Undo Instagram's export encoding, which writes UTF-8 bytes as separate characters ("Ã©" for "é")."""
    try:
        return value.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value


def canonical_url(kind: str, shortcode: str) -> str:
    kind = kind.lower()
    path = "reel" if kind.startswith("reel") else kind
    return f"https://www.instagram.com/{path}/{shortcode}/"


# --------------------------------------------------------------------------- walking the JSON


def _records(data: Any) -> list[Any]:
    """The top level is a list of records, or a dict holding one (``saved_saved_media``…)."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        lists = [value for value in data.values() if isinstance(value, list)]
        return [item for items in lists for item in items] if lists else [data]
    return []


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)


def _first_timestamp(node: Any) -> Optional[int]:
    if isinstance(node, dict):
        value = node.get("timestamp")
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return int(value)
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return None
    for child in children:
        found = _first_timestamp(child)
        if found:
            return found
    return None


def _labelled(record: Any) -> Iterator[tuple[str, str]]:
    """(label, value) pairs from ``string_map_data`` and ``label_values`` style records."""
    if isinstance(record, dict):
        for key, value in record.items():
            if isinstance(value, dict) and isinstance(value.get("value"), str):
                yield key, value["value"]
        if isinstance(record.get("label"), str) and isinstance(record.get("value"), str):
            yield record["label"], record["value"]
        for value in record.values():
            if isinstance(value, (dict, list)):
                yield from _labelled(value)
    elif isinstance(record, list):
        for value in record:
            yield from _labelled(value)


def _label_value(record: Any, labels: set[str]) -> Optional[str]:
    for label, value in _labelled(record):
        if fix_text(label).strip().lower() in labels and value.strip() and not POST_RE.search(value):
            return fix_text(value.strip())
    return None


def _titled(record: Any, titles: set[str]) -> Iterator[Any]:
    """The ``dict`` parts of blocks such as {"title": "Propriétaire", "dict": [...]} (2025 export layout)."""
    if isinstance(record, dict):
        title = record.get("title")
        if isinstance(title, str) and fix_text(title).strip().lower() in titles:
            yield record.get("dict") or []
        for value in record.values():
            if isinstance(value, (dict, list)):
                yield from _titled(value, titles)
    elif isinstance(record, list):
        for value in record:
            yield from _titled(value, titles)


def _author(record: Any) -> Optional[str]:
    for block in _titled(record, OWNER_TITLES):
        found = _label_value(block, AUTHOR_LABELS)
        if found:
            return found
    title = record.get("title") if isinstance(record, dict) else None
    if isinstance(title, str) and title.strip() and title.strip().lower() != "collection":
        return fix_text(title.strip())
    return _label_value(record, AUTHOR_LABELS)


def _caption(record: Any) -> Optional[str]:
    for label, value in _labelled(record):
        if fix_text(label).strip().lower() in CAPTION_LABELS and value.strip():
            return fix_text(value.strip())
    return None


def _hashtags(record: Any) -> list[str]:
    tags: list[str] = []
    for block in _titled(record, HASHTAG_TITLES):
        for _, value in _labelled(block):
            tag = fix_text(value).strip().lstrip("#").lower()
            if tag and tag not in tags:
                tags.append(tag)
    return tags


def _links(record: Any) -> list[tuple[str, str]]:
    return [(match.group(1), match.group(2)) for text in _strings(record) for match in POST_RE.finditer(text)]


def parse_saved_posts(data: Any) -> list[SavedPost]:
    posts: dict[str, SavedPost] = {}
    for record in _records(data):
        links = _links(record)
        if not links:
            continue
        author, saved_at = _author(record), _first_timestamp(record)
        caption, hashtags = _caption(record), _hashtags(record)
        for kind, code in links:
            if code not in posts:
                posts[code] = SavedPost(code, canonical_url(kind, code), author, saved_at,
                                        caption=caption, hashtags=hashtags)
    return list(posts.values())


def parse_collections(data: Any) -> list[tuple[SavedPost, str]]:
    """Flat layout: a record without a post link names a collection, the posts after it belong to it."""
    found: list[tuple[SavedPost, str]] = []
    current: Optional[str] = None
    for record in _records(data):
        links = _links(record)
        if not links:
            current = _label_value(record, NAME_LABELS) or current
            continue
        if not current:
            continue
        author, saved_at = _author(record), _first_timestamp(record)
        for kind, code in links:
            found.append((SavedPost(code, canonical_url(kind, code), author, saved_at), current))
    return found


# --------------------------------------------------------------------------- reading the files


def _load(raw: bytes, name: str) -> Any:
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExportError(f"{name} n'est pas un JSON lisible ({exc}).") from exc


def _missing(names: list[str]) -> ExportError:
    if any(name.lower().endswith("saved_posts.html") for name in names):
        return ExportError("Cet export est au format HTML. Refais l'export Instagram en choisissant le format JSON.")
    return ExportError(
        f"Pas de fichier {SAVED_POSTS} dans cet export. Vérifie que « Enregistrements » était coché, au format JSON."
    )


def _read_files(path: Path) -> tuple[Any, Optional[Any]]:
    if not path.exists():
        raise ExportError(f"Introuvable : {path}")
    if path.is_file() and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            posts = [n for n in names if n.replace("\\", "/").split("/")[-1] == SAVED_POSTS]
            collections = [n for n in names if n.replace("\\", "/").split("/")[-1] == SAVED_COLLECTIONS]
            if not posts:
                raise _missing(names)
            saved = _load(archive.read(posts[0]), SAVED_POSTS)
            grouped = _load(archive.read(collections[0]), SAVED_COLLECTIONS) if collections else None
            return saved, grouped
    if path.is_dir():
        posts = sorted(path.rglob(SAVED_POSTS))
        if not posts:
            raise _missing([str(p) for p in path.rglob("*")])
        posts_file = posts[0]
    elif path.suffix.lower() == ".json":
        posts_file = path
    else:
        raise ExportError(f"{path.name} : donne le .zip de l'export, son dossier dézippé ou {SAVED_POSTS}.")
    saved = _load(posts_file.read_bytes(), posts_file.name)
    sibling = posts_file.with_name(SAVED_COLLECTIONS)
    grouped = _load(sibling.read_bytes(), SAVED_COLLECTIONS) if sibling.is_file() else None
    return saved, grouped


def read_export(path: Path) -> list[SavedPost]:
    """Every saved post, newest first, with the collections it is filed in."""
    saved, grouped = _read_files(Path(path))
    posts = {post.shortcode: post for post in parse_saved_posts(saved)}
    for post, collection in parse_collections(grouped) if grouped is not None else []:
        known = posts.setdefault(post.shortcode, post)
        known.author = known.author or post.author
        known.saved_at = known.saved_at or post.saved_at
        if collection not in known.collections:
            known.collections.append(collection)
    if not posts:
        raise ExportError("Aucun post enregistré trouvé dans cet export.")
    return sorted(posts.values(), key=lambda post: post.saved_at or 0, reverse=True)
