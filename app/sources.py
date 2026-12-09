"""Find, clean and validate the link the user sent, and name its platform."""

from dataclasses import dataclass
import ipaddress
import re
import socket
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.errors import UserError

_URL_RE = re.compile(r"https?://[^\s<>\"'«»]+", re.IGNORECASE)

# host suffix -> platform key
_PLATFORMS: list[tuple[str, tuple[str, ...]]] = [
    ("instagram", ("instagram.com", "instagr.am")),
    ("youtube", ("youtube.com", "youtu.be", "youtube-nocookie.com")),
    ("tiktok", ("tiktok.com",)),
    ("facebook", ("facebook.com", "fb.watch", "fb.com")),
    ("x", ("x.com", "twitter.com")),
    ("threads", ("threads.net", "threads.com")),
    ("reddit", ("reddit.com", "redd.it")),
    ("linkedin", ("linkedin.com",)),
    ("vimeo", ("vimeo.com",)),
    ("snapchat", ("snapchat.com",)),
    ("twitch", ("twitch.tv",)),
    ("dailymotion", ("dailymotion.com", "dai.ly")),
]

PLATFORM_LABELS = {
    "instagram": "Instagram",
    "youtube": "YouTube",
    "tiktok": "TikTok",
    "facebook": "Facebook",
    "x": "X",
    "threads": "Threads",
    "reddit": "Reddit",
    "linkedin": "LinkedIn",
    "vimeo": "Vimeo",
    "snapchat": "Snapchat",
    "twitch": "Twitch",
    "dailymotion": "Dailymotion",
    "generic": "Web",
    "upload": "Fichier",
}

# Query parameters that only track the share and never change the content
_TRACKING_PARAMS = {"igsh", "igshid", "fbclid", "mibextid", "gclid"}
_PLATFORM_TRACKING_PARAMS = {
    "youtube": {"si", "feature", "pp"},
    "x": {"s", "t", "ref_src"},
    "tiktok": {"is_from_webapp", "sender_device", "_r", "_t", "web_id"},
    "facebook": {"rdid", "share_url"},
}


@dataclass(frozen=True)
class Source:
    url: str
    platform: str


def extract_url(text: Optional[str]) -> Optional[str]:
    """Return the first http(s) link found in free text (shared text often wraps the link)."""
    if not text:
        return None
    match = _URL_RE.search(text)
    if not match:
        return None
    return match.group(0).rstrip(".,;:!?)]}")


def normalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    drop = _TRACKING_PARAMS | _PLATFORM_TRACKING_PARAMS.get(detect_platform(url), set())
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in drop and not key.lower().startswith("utm_")
    ]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, urlencode(query), ""))


def detect_platform(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    for platform, suffixes in _PLATFORMS:
        if any(host == suffix or host.endswith("." + suffix) for suffix in suffixes):
            return platform
    return "generic"


def _is_public_ip(value: str) -> bool:
    ip = ipaddress.ip_address(value)
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified)


def _host_is_public(host: str) -> bool:
    """Refuse links that point at this server or its private network."""
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".internal") or host.endswith(".local"):
        return False
    try:
        return _is_public_ip(host)
    except ValueError:
        pass  # a name, not an IP literal
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return True  # unresolvable here: the download will fail with its own message
    return all(_is_public_ip(info[4][0].split("%")[0]) for info in infos)


def parse_source(text: Optional[str]) -> Source:
    """Turn what the user sent (a link, or text containing a link) into a validated Source."""
    url = extract_url(text)
    if not url:
        raise UserError("Aucun lien trouvé. Colle un lien http(s) vers une vidéo ou un post.")
    url = normalize_url(url)
    host = urlsplit(url).hostname or ""
    if "." not in host or not _host_is_public(host):
        raise UserError("Ce lien n'est pas accepté.")
    return Source(url=url, platform=detect_platform(url))
