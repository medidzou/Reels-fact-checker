"""Telegram front-end on the same pipeline: send a link or a video, get the transcript back.

Webhook mode runs inside the web app (see app.main). For local tests without a public URL:
    python -m app.telegram_bot
"""

import io
import logging
from typing import Any, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from app.config import Settings, get_settings
from app.errors import UserError
from app.jobs import JobStore
from app.links import ai_links
from app.pipeline import resolve, run_upload, run_url
from app.sources import PLATFORM_LABELS, extract_url

logger = logging.getLogger(__name__)

TELEGRAM_TEXT_LIMIT = 4096
TELEGRAM_CAPTION_LIMIT = 1024
TELEGRAM_BOT_DOWNLOAD_LIMIT = 20 * 1024 * 1024  # Bot API getFile limit
BUTTON_URL_LIMIT = 1500

METHOD_LABELS = {
    "subtitles": "sous-titres",
    "whisper": "Whisper",
    "gemini": "Gemini",
    "post_text": "texte du post",
}

HELP = (
    "Envoie-moi un lien (Instagram, YouTube, TikTok, X, Facebook…) ou directement une vidéo, "
    "un audio ou un vocal : je te renvoie le transcript, prêt à coller dans ChatGPT, Claude ou Gemini."
)


def header_line(result: dict[str, Any]) -> str:
    source = result.get("source") or {}
    parts = [PLATFORM_LABELS.get(source.get("platform") or "", "Média")]
    if source.get("title"):
        parts.append(str(source["title"])[:80])
    method = METHOD_LABELS.get(result.get("method") or "")
    if method:
        parts.append(method)
    return "📝 " + " · ".join(parts)


def keyboard(result: dict[str, Any], job_id: str, settings: Settings) -> InlineKeyboardMarkup:
    links = ai_links(result.get("transcript") or "", BUTTON_URL_LIMIT)
    rows = [
        [InlineKeyboardButton("ChatGPT", url=links["chatgpt"]), InlineKeyboardButton("Claude", url=links["claude"])],
        [InlineKeyboardButton("Gemini", url=links["gemini"])],
    ]
    if settings.base_url:
        rows.append([InlineKeyboardButton("Ouvrir dans l'app", url=f"{settings.base_url}/?job={job_id}")])
    return InlineKeyboardMarkup(rows)


def _media_filename(message: Message) -> tuple[Any, str]:
    if message.video:
        return message.video, message.video.file_name or "video.mp4"
    if message.video_note:
        return message.video_note, "video_note.mp4"
    if message.voice:
        return message.voice, "voice.ogg"
    if message.audio:
        return message.audio, message.audio.file_name or "audio.mp3"
    if message.document:
        return message.document, message.document.file_name or "file.mp4"
    return None, ""


async def _edit(message: Message, text: str, **kwargs: Any) -> None:
    try:
        await message.edit_text(text, **kwargs)
    except TelegramError as exc:
        logger.debug("edit_text failed: %s", exc)


async def send_result(original: Message, status: Message, result: dict[str, Any], job_id: str, settings: Settings) -> None:
    head = header_line(result)
    transcript = result.get("transcript") or ""
    markup = keyboard(result, job_id, settings) if transcript else None

    if not transcript:
        body = result.get("notice") or "Aucun texte trouvé."
        caption = result.get("caption")
        if caption:
            body += "\n\nLégende du post :\n" + caption
        await _edit(status, f"{head}\n\n{body}"[:TELEGRAM_TEXT_LIMIT])
        return

    full = f"{head}\n\n{transcript}"
    if len(full) <= TELEGRAM_TEXT_LIMIT:
        await _edit(status, full, reply_markup=markup)
        return

    await _edit(status, f"{head}\n\nTranscript long : le voici en fichier texte.")
    preview = transcript[: TELEGRAM_CAPTION_LIMIT - 10].rsplit(" ", 1)[0] + " …"
    await original.reply_document(
        document=io.BytesIO(transcript.encode("utf-8")),
        filename="transcript.txt",
        caption=preview,
        reply_markup=markup,
    )


async def on_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_message:
        await update.effective_message.reply_text(HELP)


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message:
        return
    settings: Settings = context.bot_data["settings"]
    jobs: JobStore = context.bot_data["jobs"]

    allowed = settings.allowed_user_ids
    user = update.effective_user
    if allowed and (not user or user.id not in allowed):
        await message.reply_text(f"🔒 Bot privé. Ton identifiant Telegram : {user.id if user else '?'}")
        return

    link = extract_url(message.text or message.caption or "")
    media, filename = _media_filename(message)
    if not link and not media:
        await message.reply_text(HELP)
        return

    status = await message.reply_text("⏳ Je récupère le contenu…")

    def on_stage(stage: str) -> None:
        if stage == "transcribing":
            context.application.create_task(_edit(status, "🎙️ Transcription en cours…"))

    try:
        if link:
            source = await resolve(link)

            async def work(cb):
                return await run_url(source, settings, cb)
        else:
            if (getattr(media, "file_size", 0) or 0) > TELEGRAM_BOT_DOWNLOAD_LIMIT:
                raise UserError("Telegram limite les bots à 20 Mo par fichier. Envoie plutôt le lien, ou passe par l'app web.")
            tg_file = await media.get_file()
            data = bytes(await tg_file.download_as_bytearray())

            async def work(cb):
                return await run_upload(data, filename, settings, cb)
    except UserError as exc:
        await _edit(status, f"❌ {exc}")
        return

    job = jobs.submit(lambda job_cb: work(lambda stage: (job_cb(stage), on_stage(stage))))
    finished = await jobs.wait(job.id)
    if not finished or finished.status != "done" or not finished.result:
        await _edit(status, f"❌ {finished.error if finished else 'Erreur inattendue.'}")
        return
    await send_result(message, status, finished.result, job.id, settings)


def build_application(settings: Settings, jobs: Optional[JobStore] = None) -> Application:
    application = Application.builder().token(settings.telegram_bot_token).concurrent_updates(True).build()
    application.bot_data["settings"] = settings
    application.bot_data["jobs"] = jobs or JobStore(settings.job_ttl_seconds)
    application.add_handler(CommandHandler(["start", "help"], on_start))
    application.add_handler(MessageHandler(~filters.COMMAND, on_message))
    return application


async def start_webhook_bot(settings: Settings, jobs: JobStore) -> Application:
    application = build_application(settings, jobs)
    await application.initialize()
    await application.start()
    if settings.base_url:
        url = f"{settings.base_url}/telegram/webhook"
        await application.bot.set_webhook(url=url, secret_token=settings.webhook_secret, allowed_updates=["message"])
        logger.info("Telegram webhook registered: %s", url)
    else:
        logger.warning("PUBLIC_URL is not set: the Telegram webhook was not registered")
    return application


async def stop_bot(application: Application) -> None:
    await application.stop()
    await application.shutdown()


async def feed_update(application: Application, data: dict[str, Any]) -> None:
    update = Update.de_json(data, application.bot)
    if update:
        await application.update_queue.put(update)


def main() -> None:  # local polling mode
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpx2"):  # request logs would contain the bot token
        logging.getLogger(name).setLevel(logging.WARNING)
    settings = get_settings()
    if not settings.telegram_enabled:
        raise SystemExit("TELEGRAM_BOT_TOKEN manquant (fichier .env).")
    logger.info("Bot Telegram en mode polling. Ctrl+C pour arrêter.")
    build_application(settings).run_polling(allowed_updates=["message"], drop_pending_updates=True)


if __name__ == "__main__":
    main()
