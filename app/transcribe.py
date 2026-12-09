"""Speech to text: Groq Whisper first (verbatim, fast, free), Gemini as fallback."""

from dataclasses import dataclass
import json
import logging
import os
import re
from typing import Any, Optional

from app.config import Settings
from app.errors import UserError

logger = logging.getLogger(__name__)

GEMINI_PROMPT = (
    "Transcribe verbatim everything that is spoken in this recording, in the original spoken language. "
    "Do not translate, summarize, correct or comment. No timestamps, no speaker labels, no title. "
    "Return JSON with two fields: \"language\" (ISO 639-1 code of the spoken language) and "
    "\"transcript\" (the full transcript, with paragraph breaks where the speaker pauses). "
    "If nobody speaks, return an empty transcript."
)

# Whisper writes these when it hears music or silence
_HALLUCINATIONS = {
    "sous-titres réalisés para la communauté d'amara.org",
    "sous-titres réalisés par la communauté d'amara.org",
    "sous-titrage st' 501",
    "sous-titrage société radio-canada",
    "merci d'avoir regardé cette vidéo !",
    "merci d'avoir regardé !",
    "thank you for watching!",
    "thanks for watching!",
    "thank you.",
    "merci.",
    "you",
    "...",
}

_LANG_CODES = {
    "french": "fr", "english": "en", "spanish": "es", "german": "de", "italian": "it",
    "portuguese": "pt", "arabic": "ar", "dutch": "nl", "russian": "ru", "turkish": "tr",
    "japanese": "ja", "chinese": "zh", "korean": "ko", "polish": "pl", "hindi": "hi",
}


@dataclass
class Transcript:
    text: str
    language: Optional[str]
    engine: str  # "whisper" | "gemini"


def _lang_code(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    value = value.strip().lower()
    return _LANG_CODES.get(value, value)


def _clean(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text or "").strip()
    if text.lower() in _HALLUCINATIONS:
        return ""
    return text


def _is_model_missing(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(k in msg for k in ("model_not_found", "does not exist", "not found", "decommissioned", "not supported"))


def transcribe_groq(paths: list[str], settings: Settings, client: Any = None) -> Transcript:
    if client is None:
        from groq import Groq

        client = Groq(api_key=settings.groq_api_key, max_retries=2, timeout=300)

    texts: list[str] = []
    language: Optional[str] = None
    models = settings.whisper_models or ["whisper-large-v3-turbo"]
    for path in paths:
        with open(path, "rb") as fh:
            data = fh.read()
        last_exc: Optional[Exception] = None
        for model in models:
            try:
                resp = client.audio.transcriptions.create(
                    model=model,
                    file=(os.path.basename(path), data),
                    response_format="verbose_json",
                    temperature=0.0,
                )
                break
            except Exception as exc:  # noqa: BLE001 - try the next model only when this one is gone
                last_exc = exc
                if not _is_model_missing(exc):
                    raise
                logger.warning("Groq model %s unavailable: %s", model, exc)
        else:
            raise last_exc or RuntimeError("no Groq model available")
        texts.append(_clean(getattr(resp, "text", "") or ""))
        extra = getattr(resp, "model_extra", None) or {}
        language = language or _lang_code(getattr(resp, "language", None) or extra.get("language"))
    return Transcript(text="\n\n".join(t for t in texts if t), language=language, engine="whisper")


def _parse_gemini(raw: str) -> tuple[str, Optional[str]]:
    raw = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if fence:
        raw = fence.group(1).strip()
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return str(data.get("transcript") or ""), _lang_code(data.get("language"))
    except json.JSONDecodeError:
        pass
    return raw, None


def _gemini_client(settings: Settings, client: Any = None) -> Any:
    if client is not None:
        return client
    from google import genai

    return genai.Client(api_key=settings.gemini_api_key)


def _gemini_config(**extra: Any) -> Any:
    from google.genai import types

    return types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema={
            "type": "OBJECT",
            "properties": {"language": {"type": "STRING"}, "transcript": {"type": "STRING"}},
            "required": ["language", "transcript"],
        },
        temperature=0.0,
        **extra,
    )


def _gemini_generate(client: Any, settings: Settings, contents: list[Any], config: Any) -> tuple[str, Optional[str]]:
    """Ask each configured model in turn; return (transcript, language) from the first that answers."""
    last_exc: Optional[Exception] = None
    for model in settings.gemini_model_list or ["gemini-3.5-flash-lite"]:
        try:
            resp = client.models.generate_content(model=model, contents=contents, config=config)
        except Exception as exc:  # noqa: BLE001 - quota or missing model: try the next one
            last_exc = exc
            logger.warning("Gemini model %s failed: %s", model, exc)
            continue
        text, lang = _parse_gemini(getattr(resp, "text", "") or "")
        return _clean(text), lang
    raise last_exc or RuntimeError("no Gemini model available")


def transcribe_gemini(paths: list[str], settings: Settings, client: Any = None) -> Transcript:
    from google.genai import types

    client = _gemini_client(settings, client)
    config = _gemini_config()
    texts: list[str] = []
    language: Optional[str] = None
    for path in paths:
        with open(path, "rb") as fh:
            part = types.Part.from_bytes(data=fh.read(), mime_type="audio/mpeg")
        text, lang = _gemini_generate(client, settings, [part, GEMINI_PROMPT], config)
        texts.append(text)
        language = language or lang
    return Transcript(text="\n\n".join(t for t in texts if t), language=language, engine="gemini")


# One frame every 5 seconds at low resolution: the speech is what matters, frames only cost tokens.
REMOTE_VIDEO_FPS = 0.2


def transcribe_remote_video(url: str, settings: Settings, client: Any = None) -> Transcript:
    """Let Gemini read a public YouTube video itself, for when YouTube blocks the server's download."""
    if not settings.gemini_api_key:
        raise UserError(
            "YouTube bloque le téléchargement depuis le serveur. Ajoute GEMINI_API_KEY pour transcrire "
            "les vidéos YouTube, ou télécharge la vidéo et envoie le fichier."
        )
    from google.genai import types

    client = _gemini_client(settings, client)
    part = types.Part(
        file_data=types.FileData(file_uri=url, mime_type="video/*"),
        video_metadata=types.VideoMetadata(fps=REMOTE_VIDEO_FPS),
    )
    config = _gemini_config(media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW)
    try:
        text, language = _gemini_generate(client, settings, [part, GEMINI_PROMPT], config)
    except Exception as exc:  # noqa: BLE001 - every model failed
        logger.warning("Gemini could not read %s: %s", url, exc)
        raise UserError(
            "YouTube bloque le téléchargement depuis le serveur et Gemini n'a pas pu lire la vidéo "
            "(vidéo privée, réservée aux membres, ou quota atteint). Télécharge-la et envoie le fichier."
        ) from exc
    return Transcript(text=text, language=language, engine="gemini")


def transcribe(paths: list[str], settings: Settings) -> Transcript:
    """Transcribe audio files (in order) with the first engine that works."""
    engines = []
    if settings.groq_api_key:
        engines.append(("Groq", transcribe_groq))
    if settings.gemini_api_key:
        engines.append(("Gemini", transcribe_gemini))
    if not engines:
        raise UserError("Aucun moteur de transcription configuré (GROQ_API_KEY ou GEMINI_API_KEY).")

    for name, engine in engines:
        try:
            return engine(paths, settings)
        except Exception as exc:  # noqa: BLE001 - fall through to the next engine
            logger.warning("%s transcription failed: %s", name, exc, exc_info=True)
    raise UserError("La transcription a échoué (quota atteint ou service indisponible). Réessaie dans un moment.")
