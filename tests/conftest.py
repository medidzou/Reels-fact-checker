import socket

import pytest

from app.config import Settings

PUBLIC_IP = "93.184.216.34"
PRIVATE_HOSTS = {"intranet.example": "10.0.0.5", "rebind.example": "127.0.0.1"}


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    """No real DNS in tests: every name is public except a few known private ones."""

    def getaddrinfo(host, *args, **kwargs):
        ip = PRIVATE_HOSTS.get(host, PUBLIC_IP)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

    monkeypatch.setattr("app.sources.socket.getaddrinfo", getaddrinfo)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        groq_api_key="test-groq",
        gemini_api_key="test-gemini",
        app_access_key="",
        telegram_bot_token="",
        public_url="https://transcript.example",
        rate_limit_per_minute=100,
        rate_limit_per_hour=1000,
        global_limit_per_hour=1000,
    )
