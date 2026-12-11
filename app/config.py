"""Application settings, read from environment variables (and a local .env file)."""

from functools import lru_cache
import hashlib

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _split(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Transcription engines (Groq Whisper first, Gemini as fallback)
    groq_api_key: str = ""
    groq_whisper_models: str = "whisper-large-v3-turbo,whisper-large-v3"
    gemini_api_key: str = ""
    gemini_models: str = "gemini-3.5-flash-lite,gemini-3.5-flash"

    # Optional shared secret protecting the API (and therefore the API quotas)
    app_access_key: str = ""

    # Public base URL of the deployed app (Render sets RENDER_EXTERNAL_URL automatically)
    public_url: str = Field(default="", validation_alias=AliasChoices("PUBLIC_URL", "RENDER_EXTERNAL_URL"))

    # Telegram (optional)
    telegram_bot_token: str = ""
    telegram_webhook_secret: str = ""
    telegram_allowed_users: str = ""

    # Cookies for platforms that require a login (Netscape cookies.txt path, or a raw Instagram sessionid)
    cookies_file: str = ""
    instagram_cookies: str = ""

    # "To transcribe" list: issues opened from the iPhone Shortcut in this GitHub repository (read by the batch)
    github_token: str = ""  # empty: use the signed-in GitHub CLI (gh auth token)
    inbox_repo: str = "medidzou/reels-transcripts"

    # Limits
    max_upload_mb: int = 25
    max_duration_min: int = 60
    max_concurrent_jobs: int = 2
    job_ttl_seconds: int = 3600
    rate_limit_per_minute: int = 5
    rate_limit_per_hour: int = 30
    global_limit_per_hour: int = 120

    @property
    def whisper_models(self) -> list[str]:
        return _split(self.groq_whisper_models)

    @property
    def gemini_model_list(self) -> list[str]:
        return _split(self.gemini_models)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def base_url(self) -> str:
        return self.public_url.strip().rstrip("/")

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.telegram_bot_token.strip())

    @property
    def webhook_secret(self) -> str:
        """Secret Telegram sends back in X-Telegram-Bot-Api-Secret-Token.

        Derived from the bot token when not set explicitly, so no extra variable is needed.
        """
        if self.telegram_webhook_secret.strip():
            return self.telegram_webhook_secret.strip()
        return hashlib.sha256(f"webhook:{self.telegram_bot_token}".encode()).hexdigest()[:48]

    @property
    def allowed_user_ids(self) -> set[int]:
        ids: set[int] = set()
        for item in _split(self.telegram_allowed_users):
            if item.lstrip("-").isdigit():
                ids.add(int(item))
        return ids


@lru_cache
def get_settings() -> Settings:
    return Settings()
