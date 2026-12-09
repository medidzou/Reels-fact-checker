"""Pick the right subtitle track from yt-dlp metadata and turn WebVTT/SRT into plain text."""

import html
import re
from typing import Any, Optional

_TIMING_RE = re.compile(
    r"(?P<start>(?:\d+:)?\d{1,2}:\d{2}[.,]\d{1,3})\s*-->\s*(?P<end>(?:\d+:)?\d{1,2}:\d{2}[.,]\d{1,3})"
)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_SENTENCE_END = (".", "!", "?", "…", "»", '"')

PREFERRED_EXTS = ("vtt", "srt")


def _seconds(stamp: str) -> float:
    parts = stamp.replace(",", ".").split(":")
    total = 0.0
    for part in parts:
        total = total * 60 + float(part)
    return total


def _base_lang(code: str) -> str:
    return code.split("-")[0].lower()


def _pick_format(tracks: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    for ext in PREFERRED_EXTS:
        for track in tracks:
            if track.get("ext") == ext and track.get("url"):
                return track
    return None


def choose_track(info: dict[str, Any]) -> Optional[tuple[str, dict[str, Any], bool]]:
    """Return (language, track, is_automatic) for the subtitles matching the spoken language.

    Manual subtitles win. Automatic captions are only used in their original language
    (YouTube offers machine translations into dozens of languages; those are skipped).
    """
    spoken = (info.get("language") or "").lower()

    manual = {
        lang: tracks
        for lang, tracks in (info.get("subtitles") or {}).items()
        if lang != "live_chat" and isinstance(tracks, list)
    }
    if manual:
        candidates: list[str] = []
        if spoken:
            candidates += [lang for lang in manual if lang.lower() == spoken]
            candidates += [lang for lang in manual if _base_lang(lang) == _base_lang(spoken)]
        if not spoken and len(manual) == 1:
            candidates += list(manual)
        for lang in candidates:
            track = _pick_format(manual[lang])
            if track:
                return lang, track, False

    auto = {
        lang: tracks
        for lang, tracks in (info.get("automatic_captions") or {}).items()
        if isinstance(tracks, list)
    }
    if auto:
        # Auto-dubbed videos carry one "-orig" track per dubbed audio language: keep the spoken one.
        orig = [lang for lang in auto if lang.endswith("-orig")]
        candidates = []
        if spoken:
            candidates += [lang for lang in orig if _base_lang(lang.removesuffix("-orig")) == _base_lang(spoken)]
            candidates += [lang for lang in auto if lang.lower() == spoken]
        if len(orig) == 1:
            candidates += orig
        for lang in candidates:
            track = _pick_format(auto[lang])
            if track:
                return lang.removesuffix("-orig"), track, True
    return None


def subtitles_to_text(raw: str) -> str:
    """Convert WebVTT or SRT content into readable paragraphs.

    Rolling captions (each cue repeating the previous line) are de-duplicated, markup and
    timestamps are removed, and a new paragraph starts after a pause or a long block.
    """
    paragraphs: list[list[str]] = [[]]
    last_line = ""
    prev_end: Optional[float] = None
    in_cue = False
    skip_block = False

    just_timed = False
    for raw_line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            if raw_line and just_timed:
                continue  # YouTube auto captions put a lone space right after the timing line
            in_cue = False  # an empty line ends a cue or a header block
            skip_block = False
            continue
        just_timed = False
        if line.startswith("WEBVTT") or (not in_cue and line.startswith(("NOTE", "STYLE", "REGION"))):
            skip_block = True
            continue
        if skip_block:
            continue
        timing = _TIMING_RE.search(line)
        if timing:
            start, end = _seconds(timing["start"]), _seconds(timing["end"])
            current = paragraphs[-1]
            text_so_far = " ".join(current)
            if current and prev_end is not None and (
                start - prev_end >= 2.0 or (len(text_so_far) > 700 and text_so_far.endswith(_SENTENCE_END))
            ):
                paragraphs.append([])
            prev_end = end
            in_cue = True
            just_timed = True
            continue
        if not in_cue:
            continue  # SRT cue numbers, headers
        text = html.unescape(_TAG_RE.sub("", line))
        text = _SPACE_RE.sub(" ", text).strip()
        if not text or text == last_line:
            continue
        # Rolling captions sometimes repeat the previous line as a prefix of the new one
        if last_line and text.startswith(last_line + " "):
            text = text[len(last_line) + 1 :]
        paragraphs[-1].append(text)
        last_line = _SPACE_RE.sub(" ", html.unescape(_TAG_RE.sub("", line))).strip()

    blocks = [" ".join(p).strip() for p in paragraphs]
    return "\n\n".join(b for b in blocks if b)
