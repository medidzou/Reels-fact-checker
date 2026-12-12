"""Get what a link contains: metadata, existing subtitles, the audio, or the text of a post."""

from dataclasses import dataclass
import html
import json
import logging
import os
from pathlib import Path
import re
import shutil
from typing import Any, Optional

import httpx
import yt_dlp

from app import audio
from app.config import Settings
from app.errors import UserError
from app.sources import Source, _host_is_public
from app.subtitles import choose_track, subtitles_to_text

logger = logging.getLogger(__name__)

BROWSER_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Mobile Safari/537.36"
)
MAX_DOWNLOAD_BYTES = 200 * 1024 * 1024
MAX_PAGE_BYTES = 2 * 1024 * 1024
CAPTION_MAX_CHARS = 5000

# On these sites a link always points to a video: "no formats" means the site blocked us, not a text post.
VIDEO_ONLY_PLATFORMS = {"youtube", "vimeo", "twitch", "dailymotion"}
# yt-dlp messages that mean YouTube refused this server (datacenter IP), not that the video is gone.
_YOUTUBE_BLOCK_HINTS = ("sign in", "not a bot", "confirm you", "login", "log in", "po token", "po_token",
                        "requested format", "no formats", "only images", "challenge", "unable to extract")
_YOUTUBE_ID_RE = re.compile(r"(?:v=|youtu\.be/|/shorts/|/live/|/embed/|/v/)([A-Za-z0-9_-]{11})")


@dataclass
class FetchResult:
    platform: str
    url: str
    title: Optional[str] = None
    author: Optional[str] = None
    duration: Optional[float] = None
    caption: Optional[str] = None
    language: Optional[str] = None
    subtitles_text: Optional[str] = None
    subtitles_auto: bool = False
    audio_path: Optional[str] = None
    post_text: Optional[str] = None
    # A public video link that the transcription engine can read itself (YouTube blocked our download)
    remote_video_url: Optional[str] = None


class _QuietLogger:
    """Keeps yt-dlp quiet but records its warnings: they explain why formats are missing."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        self.warnings.append(msg)
        logger.info("yt-dlp: %s", msg)

    def error(self, msg: str) -> None:
        logger.info("yt-dlp: %s", msg)


def youtube_watch_url(url: str, video_id: Optional[str] = None) -> Optional[str]:
    """Canonical watch URL (the form Gemini accepts) for any YouTube link."""
    if not (video_id and re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id)):
        match = _YOUTUBE_ID_RE.search(url)
        video_id = match.group(1) if match else None
    return f"https://www.youtube.com/watch?v={video_id}" if video_id else None


# --------------------------------------------------------------------------- cookies


def _netscape_from_sessionid(raw: str) -> str:
    sessionid = raw.replace("sessionid=", "").strip()
    return "# Netscape HTTP Cookie File\n" f".instagram.com\tTRUE\t/\tTRUE\t2147483647\tsessionid\t{sessionid}\n"


def cookie_file(settings: Settings, workdir: str, platform: str) -> Optional[str]:
    """Return a private copy of the cookies file for yt-dlp (it writes cookies back on exit)."""
    target = os.path.join(workdir, "cookies.txt")
    if settings.cookies_file and os.path.isfile(settings.cookies_file):
        shutil.copyfile(settings.cookies_file, target)
        return target
    raw = settings.instagram_cookies.strip()
    if raw and platform == "instagram":
        content = raw if raw.startswith("# Netscape") else _netscape_from_sessionid(raw)
        Path(target).write_text(content, encoding="utf-8")
        return target
    return None


# --------------------------------------------------------------------------- errors


def friendly_error(message: str) -> str:
    text = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*)?([\w-]+:\s*)?", "", message.strip())
    low = text.lower()
    if any(k in low for k in ("login", "log in", "sign in", "cookies", "private", "rate-limit", "rate limit",
                               "not a bot", "authentication", "restricted", "not available", "inaccessible")):
        return ("La plateforme bloque l'accès à ce contenu sans connexion (compte privé ou protection anti-robots). "
                "Télécharge la vidéo et envoie le fichier directement.")
    if "unsupported url" in low:
        return "Ce lien n'est pas pris en charge. Envoie directement le fichier vidéo."
    if any(k in low for k in ("404", "does not exist", "not found", "removed", "deleted", "unavailable")):
        return "Contenu introuvable : il a été supprimé ou le lien est incorrect."
    if "max-filesize" in low or "larger than" in low:
        return "Le média est trop volumineux."
    return "Impossible de récupérer ce contenu. Télécharge la vidéo et envoie le fichier directement."


# --------------------------------------------------------------------------- yt-dlp


def _ydl_opts(workdir: str, cookies: Optional[str], log: Optional[_QuietLogger] = None) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(workdir, "media.%(ext)s"),
        "noplaylist": True,
        "playlistend": 5,
        "ignore_no_formats_error": True,
        "max_filesize": MAX_DOWNLOAD_BYTES,
        "socket_timeout": 20,
        "retries": 2,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": log or _QuietLogger(),
        "http_headers": {"User-Agent": BROWSER_UA},
    }
    ffmpeg_dir = audio.ffmpeg_dir()
    if ffmpeg_dir:
        opts["ffmpeg_location"] = ffmpeg_dir
    if cookies:
        opts["cookiefile"] = cookies
    return opts


def _pick_entry(info: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (entry, parent) — the first entry with media for playlists/carousels."""
    if info.get("_type") in ("playlist", "multi_video"):
        entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
        with_media = [e for e in entries if e.get("formats") or e.get("url")]
        if with_media or entries:
            return (with_media or entries)[0], info
    return info, info


def _downloaded_file(result: Any, workdir: str) -> Optional[str]:
    if isinstance(result, dict):
        for item in result.get("requested_downloads") or []:
            path = item.get("filepath")
            if path and os.path.isfile(path):
                return path
    for path in sorted(Path(workdir).glob("media.*")):
        if path.suffix not in (".part", ".ytdl") and path.stat().st_size > 0:
            return str(path)
    return None


def _clean_caption(text: Optional[str]) -> Optional[str]:
    if not text or not text.strip():
        return None
    text = text.strip()
    return text if len(text) <= CAPTION_MAX_CHARS else text[:CAPTION_MAX_CHARS].rstrip() + "…"


# --------------------------------------------------------------------------- fallbacks


def _guarded_client(timeout: float = 12.0) -> httpx.Client:
    def check(request: httpx.Request) -> None:
        if not _host_is_public(request.url.host):
            raise UserError("Ce lien n'est pas accepté.")

    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        max_redirects=5,
        headers={"User-Agent": BROWSER_UA, "Accept-Language": "fr,en;q=0.8"},
        event_hooks={"request": [check]},
    )


def _read_limited(response: httpx.Response) -> str:
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        chunks.append(chunk)
        size += len(chunk)
        if size > MAX_PAGE_BYTES:
            break
    return b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")


def _html_to_text(fragment: str) -> str:
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.IGNORECASE)
    fragment = re.sub(r"<[^>]+>", "", fragment)
    return html.unescape(fragment).strip()


def _meta(page: str, *names: str) -> Optional[str]:
    for name in names:
        for pattern in (
            rf'<meta[^>]+(?:property|name)=["\']{re.escape(name)}["\'][^>]*content=["\']([^"\']*)["\']',
            rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]*(?:property|name)=["\']{re.escape(name)}["\']',
        ):
            match = re.search(pattern, page, re.IGNORECASE)
            if match and match.group(1).strip():
                return html.unescape(match.group(1)).strip()
    return None


def fetch_post_text(source: Source) -> Optional[tuple[str, Optional[str], Optional[str]]]:
    """Text of a post without media: (text, title, author), or None."""
    try:
        with _guarded_client() as client:
            if source.platform == "x":
                resp = client.get(
                    "https://publish.twitter.com/oembed",
                    params={"url": source.url, "omit_script": "1", "dnt": "true"},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    match = re.search(r"<p[^>]*>(.*?)</p>", data.get("html", ""), re.DOTALL | re.IGNORECASE)
                    if match:
                        return _html_to_text(match.group(1)), None, data.get("author_name")
                return None
            with client.stream("GET", source.url) as resp:
                if resp.status_code != 200:
                    return None
                page = _read_limited(resp)
    except UserError:
        raise
    except (httpx.HTTPError, json.JSONDecodeError, ValueError) as exc:
        logger.info("Post text fallback failed for %s: %s", source.url, exc)
        return None
    text = _meta(page, "og:description", "twitter:description", "description")
    title = _meta(page, "og:title", "twitter:title")
    if not text:
        return None
    return text, title, None


def _instagram_shortcode(url: str) -> Optional[str]:
    match = re.search(r"/(?:reels?|p|tv)/([A-Za-z0-9_-]+)", url)
    return match.group(1) if match else None


def instagram_embed_media(url: str, workdir: str) -> Optional[str]:
    """Last resort for Instagram: read the public embed page and download the video it points to."""
    shortcode = _instagram_shortcode(url)
    if not shortcode:
        return None
    page = ""
    for embed in (f"https://www.instagram.com/p/{shortcode}/embed/captioned/", f"https://www.instagram.com/p/{shortcode}/embed/"):
        page = _get_text(embed)
        if page and ".mp4" in page:
            break
    else:
        return None
    match = re.search(r'https?:[\\/A-Za-z0-9_.\-~%]+\.mp4[\\/A-Za-z0-9_.\-~%&=?#]*', page)
    if not match:
        return None
    video_url = match.group(0).replace("\\/", "/").replace("\\", "").replace("&amp;", "&")
    target = os.path.join(workdir, f"{shortcode}.mp4")
    if _download(video_url, target):
        return target
    return None


def _get_text(url: str) -> str:
    try:
        from curl_cffi import requests as cffi_requests  # imitates a real browser, helps with Instagram

        resp = cffi_requests.get(url, impersonate="chrome", timeout=12)
        if resp.status_code == 200:
            return resp.text
    except Exception as exc:  # noqa: BLE001 - optional accelerator, fall back to httpx
        logger.debug("curl_cffi failed for %s: %s", url, exc)
    try:
        with _guarded_client() as client:
            resp = client.get(url)
            return resp.text if resp.status_code == 200 else ""
    except httpx.HTTPError:
        return ""


def _download(url: str, target: str) -> bool:
    try:
        with _guarded_client(timeout=30) as client, client.stream("GET", url) as resp:
            if resp.status_code != 200:
                return False
            size = 0
            with open(target, "wb") as fh:
                for chunk in resp.iter_bytes(65536):
                    size += len(chunk)
                    if size > MAX_DOWNLOAD_BYTES:
                        return False
                    fh.write(chunk)
        return size > 0
    except httpx.HTTPError as exc:
        logger.info("Direct download failed: %s", exc)
        return False


# --------------------------------------------------------------------------- main entry


def fetch_source(source: Source, workdir: str, settings: Settings) -> FetchResult:
    """Collect the best available text source for a link, cheapest first.

    1. subtitles already published with the video (no transcription needed);
    2. otherwise the audio track, downloaded for transcription;
    3. for posts without media, the text of the post.
    """
    cookies = cookie_file(settings, workdir, source.platform)
    if source.platform != "instagram" or not cookies:
        return _fetch(source, workdir, settings, cookies)
    # Public reels need no login, and an expired session makes Instagram refuse them: visitor first.
    try:
        return _fetch(source, workdir, settings, None)
    except UserError as refused:
        try:
            return _fetch(source, workdir, settings, cookies)
        except UserError:
            raise refused from None


def _fetch(source: Source, workdir: str, settings: Settings, cookies: Optional[str]) -> FetchResult:
    result = FetchResult(platform=source.platform, url=source.url)
    log = _QuietLogger()

    with yt_dlp.YoutubeDL(_ydl_opts(workdir, cookies, log)) as ydl:
        try:
            info = ydl.extract_info(source.url, download=False)
        except yt_dlp.utils.DownloadError as exc:
            return _recover(source, workdir, result, str(exc))

        if not isinstance(info, dict):
            raise UserError("Impossible de lire ce contenu.")
        entry, parent = _pick_entry(info)
        result.title = entry.get("title") or parent.get("title")
        result.author = entry.get("uploader") or entry.get("channel") or parent.get("uploader")
        result.duration = entry.get("duration")
        result.caption = _clean_caption(entry.get("description") or parent.get("description"))
        result.language = entry.get("language")
        result.url = entry.get("webpage_url") or source.url

        track = choose_track(entry)
        if track:
            lang, fmt, is_auto = track
            try:
                raw = ydl.urlopen(fmt["url"]).read().decode("utf-8", errors="replace")
                text = subtitles_to_text(raw)
            except Exception as exc:  # noqa: BLE001 - subtitles are only a shortcut
                logger.info("Subtitles download failed (%s), falling back to audio", exc)
                text = ""
            if text:
                result.subtitles_text = text
                result.subtitles_auto = is_auto
                result.language = lang
                return result

        if not (entry.get("formats") or entry.get("url")):
            reason = " ".join(log.warnings) or "no formats"
            if source.platform == "youtube":
                result.remote_video_url = youtube_watch_url(result.url, entry.get("id"))
                if result.remote_video_url:
                    logger.info("YouTube gave no formats, handing the link to the transcription engine")
                    return result
            if source.platform in VIDEO_ONLY_PLATFORMS:
                raise UserError(friendly_error(reason if reason != "no formats" else "login required"))
            result.post_text = result.caption
            if not result.post_text:
                fallback = fetch_post_text(source)
                if fallback:
                    result.post_text = fallback[0]
            if result.post_text:
                return result
            raise UserError("Aucune vidéo ni texte exploitable à ce lien.")

        max_seconds = settings.max_duration_min * 60
        if result.duration and result.duration > max_seconds:
            raise UserError(
                f"Vidéo trop longue ({round(result.duration / 60)} min) et sans sous-titres. "
                f"Limite : {settings.max_duration_min} min."
            )

        try:
            downloaded = ydl.process_ie_result(entry, download=True)
        except yt_dlp.utils.DownloadError as exc:
            return _recover(source, workdir, result, str(exc))

    result.audio_path = _downloaded_file(downloaded, workdir)
    if not result.audio_path:
        raise UserError("Le téléchargement n'a produit aucun fichier.")
    return result


def _recover(source: Source, workdir: str, result: FetchResult, error: str) -> FetchResult:
    """yt-dlp failed: try the platform-specific fallbacks before giving up."""
    logger.info("yt-dlp failed for %s: %s", source.url, error)
    low = error.lower()
    if source.platform == "youtube" and any(k in low for k in _YOUTUBE_BLOCK_HINTS):
        result.remote_video_url = youtube_watch_url(result.url or source.url) or youtube_watch_url(source.url)
        if result.remote_video_url:
            return result
    if source.platform == "instagram":
        media = instagram_embed_media(source.url, workdir)
        if media:
            result.audio_path = media
            return result
    if source.platform not in VIDEO_ONLY_PLATFORMS and any(k in low for k in ("no video", "no media", "unsupported url", "no formats", "there's no video")):
        fallback = fetch_post_text(source)
        if fallback:
            result.post_text, title, author = fallback
            result.title = result.title or title
            result.author = result.author or author
            return result
    raise UserError(friendly_error(error))
