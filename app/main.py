"""Web server: the API, the web app (PWA) and the optional Telegram webhook."""

from contextlib import asynccontextmanager
import hmac
import logging
import mimetypes
import os
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import UploadFile

from app.config import Settings, get_settings
from app.errors import UserError
from app.jobs import JobStore
from app.pipeline import ALLOWED_UPLOAD_EXTENSIONS, resolve, run_upload, run_url
from app.ratelimit import RateLimiter

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/javascript", ".js")

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; img-src 'self' data:; "
        "connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Strict-Transport-Security": "max-age=31536000",
}


def _configure_logging() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpx2"):  # request logs would contain the Telegram bot token
        logging.getLogger(name).setLevel(logging.WARNING)


def _error(status: int, message: str, headers: Optional[dict[str, str]] = None) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status, headers=headers)


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or get_settings()
    _configure_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.telegram = None
        if settings.telegram_enabled:
            from app.telegram_bot import start_webhook_bot

            try:
                app.state.telegram = await start_webhook_bot(settings, app.state.jobs)
            except Exception:  # noqa: BLE001 - the web app must start even if Telegram is down
                logger.exception("Telegram bot failed to start")
        yield
        if app.state.telegram:
            from app.telegram_bot import stop_bot

            await stop_bot(app.state.telegram)

    app = FastAPI(title="Transcript", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.jobs = JobStore(settings.job_ttl_seconds)
    app.state.telegram = None
    limiter = RateLimiter([(settings.rate_limit_per_minute, 60), (settings.rate_limit_per_hour, 3600)])
    global_limiter = RateLimiter([(settings.global_limit_per_hour, 3600)])
    app.state.limiters = (limiter, global_limiter)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException):
        return _error(exc.status_code, str(exc.detail), getattr(exc, "headers", None))

    def client_ip(request: Request) -> str:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.client.host if request.client else "unknown"

    def require_key(request: Request) -> None:
        expected = settings.app_access_key
        if expected and not hmac.compare_digest(request.headers.get("x-access-key", ""), expected):
            raise HTTPException(401, "Clé d'accès requise.")

    def check_rate(request: Request) -> None:
        wait = limiter.check(client_ip(request)) or global_limiter.check("*")
        if wait:
            raise HTTPException(429, f"Trop de demandes. Réessaie dans {wait} s.", headers={"Retry-After": str(wait)})

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/config")
    async def config() -> dict[str, Any]:
        return {
            "auth_required": bool(settings.app_access_key),
            "max_upload_mb": settings.max_upload_mb,
            "telegram": settings.telegram_enabled,
        }

    @app.post("/api/jobs", status_code=202)
    async def create_job(request: Request):
        require_key(request)
        check_rate(request)
        jobs: JobStore = app.state.jobs
        content_type = request.headers.get("content-type", "")

        if content_type.startswith("multipart/form-data"):
            declared = request.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > settings.max_upload_bytes + 1024 * 1024:
                raise HTTPException(413, f"Fichier trop volumineux (max {settings.max_upload_mb} Mo).")
            form = await request.form(max_files=1, max_fields=5)
            upload = form.get("file")
            if not isinstance(upload, UploadFile) or not upload.filename:
                raise HTTPException(400, "Aucun fichier reçu.")
            filename = os.path.basename(upload.filename)
            if os.path.splitext(filename)[1].lower() not in ALLOWED_UPLOAD_EXTENSIONS:
                raise HTTPException(400, "Format non pris en charge. Envoie une vidéo ou un audio (MP4, MOV, MP3, M4A, WAV…).")
            data = await upload.read(settings.max_upload_bytes + 1)
            await upload.close()
            if len(data) > settings.max_upload_bytes:
                raise HTTPException(413, f"Fichier trop volumineux (max {settings.max_upload_mb} Mo).")
            if not data:
                raise HTTPException(400, "Le fichier est vide.")

            async def work(on_stage):
                return await run_upload(data, filename, settings, on_stage)
        else:
            try:
                payload = await request.json()
            except ValueError:
                raise HTTPException(400, "Requête invalide : JSON attendu.") from None
            text = (payload.get("url") or payload.get("text")) if isinstance(payload, dict) else None
            if not isinstance(text, str) or not text.strip():
                raise HTTPException(400, "Colle un lien à transcrire.")
            try:
                source = await resolve(text[:2000])
            except UserError as exc:
                raise HTTPException(400, str(exc)) from None

            async def work(on_stage):
                return await run_url(source, settings, on_stage)

        job = jobs.submit(work)
        return JSONResponse({"id": job.id, "status": job.status}, status_code=202)

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str, request: Request):
        require_key(request)
        job = app.state.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Transcript introuvable ou expiré.")
        return job.public()

    @app.post("/telegram/webhook")
    async def telegram_webhook(request: Request):
        bot_app = app.state.telegram
        if bot_app is None:
            raise HTTPException(404, "Not found")
        secret = request.headers.get("x-telegram-bot-api-secret-token", "")
        if not hmac.compare_digest(secret, settings.webhook_secret):
            raise HTTPException(403, "Forbidden")
        try:
            data = await request.json()
        except ValueError:
            raise HTTPException(400, "Bad request") from None
        from app.telegram_bot import feed_update

        await feed_update(bot_app, data)
        return {"ok": True}

    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


app = create_app()
