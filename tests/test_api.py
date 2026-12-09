import time

import pytest
from fastapi.testclient import TestClient

from app import main
from app.errors import UserError

RESULT = {"transcript": "Bonjour", "language": "fr", "method": "whisper", "notice": None, "source": {}, "caption": None}


@pytest.fixture
def make_client(monkeypatch, settings):
    calls = {}

    async def fake_run_url(source, s, on_stage):
        calls["url"] = source.url
        on_stage("fetching")
        if "fail" in source.url:
            raise UserError("Contenu introuvable.")
        if "crash" in source.url:
            raise RuntimeError("secret internal detail")
        return RESULT

    async def fake_run_upload(data, filename, s, on_stage):
        calls["upload"] = (len(data), filename)
        return RESULT

    monkeypatch.setattr(main, "run_url", fake_run_url)
    monkeypatch.setattr(main, "run_upload", fake_run_upload)

    def factory(**overrides):
        for key, value in overrides.items():
            setattr(settings, key, value)
        client = TestClient(main.create_app(settings))
        client.calls = calls
        return client

    return factory


def wait_job(client, job_id, headers=None):
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}", headers=headers).json()
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_health_and_config(make_client):
    with make_client(app_access_key="k") as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/api/config").json() == {"auth_required": True, "max_upload_mb": 25, "telegram": False}


def test_static_app_and_security_headers(make_client):
    with make_client() as client:
        page = client.get("/")
        assert page.status_code == 200 and "Transcript" in page.text
        csp = page.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "unsafe-inline" not in csp
        assert page.headers["x-frame-options"] == "DENY"
        assert client.get("/manifest.webmanifest").headers["content-type"].startswith("application/manifest+json")
        assert client.get("/sw.js").status_code == 200


def test_link_job_lifecycle(make_client):
    with make_client() as client:
        response = client.post("/api/jobs", json={"url": "Regarde https://www.instagram.com/reel/abc/?igsh=xyz"})
        assert response.status_code == 202
        job = wait_job(client, response.json()["id"])
        assert job["status"] == "done" and job["result"] == RESULT
        assert client.calls["url"] == "https://www.instagram.com/reel/abc/"
        assert client.get("/api/jobs/unknown").status_code == 404


def test_user_error_is_reported_and_internal_error_is_hidden(make_client):
    with make_client() as client:
        failed = wait_job(client, client.post("/api/jobs", json={"url": "https://example.org/fail"}).json()["id"])
        assert failed["status"] == "error" and failed["error"] == "Contenu introuvable."
        crashed = wait_job(client, client.post("/api/jobs", json={"url": "https://example.org/crash"}).json()["id"])
        assert crashed["status"] == "error" and "secret" not in crashed["error"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"json": {"url": "pas un lien"}},
        {"json": {"url": "http://127.0.0.1:8000/"}},
        {"json": {}},
        {"json": ["https://example.org"]},
        {"content": b"not json", "headers": {"content-type": "application/json"}},
    ],
)
def test_bad_link_requests(make_client, kwargs):
    with make_client() as client:
        response = client.post("/api/jobs", **kwargs)
        assert response.status_code == 400
        assert response.json()["error"]


def test_upload_job(make_client):
    with make_client() as client:
        response = client.post("/api/jobs", files={"file": ("clip.mp4", b"video-bytes", "video/mp4")})
        assert response.status_code == 202
        assert wait_job(client, response.json()["id"])["status"] == "done"
        assert client.calls["upload"] == (11, "clip.mp4")


def test_upload_checks(make_client):
    with make_client(max_upload_mb=1) as client:
        too_big = client.post("/api/jobs", files={"file": ("clip.mp4", b"x" * (1024 * 1024 + 1), "video/mp4")})
        assert too_big.status_code == 413
        wrong_type = client.post("/api/jobs", files={"file": ("doc.pdf", b"x", "application/pdf")})
        assert wrong_type.status_code == 400
        empty = client.post("/api/jobs", files={"file": ("clip.mp4", b"", "video/mp4")})
        assert empty.status_code == 400
        no_file = client.post("/api/jobs", files={"other": ("clip.mp4", b"x", "video/mp4")})
        assert no_file.status_code == 400


def test_access_key(make_client):
    with make_client(app_access_key="s3cret") as client:
        assert client.post("/api/jobs", json={"url": "https://youtu.be/abc"}).status_code == 401
        wrong = client.post("/api/jobs", json={"url": "https://youtu.be/abc"}, headers={"X-Access-Key": "nope"})
        assert wrong.status_code == 401
        headers = {"X-Access-Key": "s3cret"}
        response = client.post("/api/jobs", json={"url": "https://youtu.be/abc"}, headers=headers)
        assert response.status_code == 202
        job_id = response.json()["id"]
        assert client.get(f"/api/jobs/{job_id}").status_code == 401
        assert wait_job(client, job_id, headers)["status"] == "done"


def test_rate_limit(make_client):
    with make_client(rate_limit_per_minute=2) as client:
        for _ in range(2):
            assert client.post("/api/jobs", json={"url": "https://youtu.be/abc"}).status_code == 202
        limited = client.post("/api/jobs", json={"url": "https://youtu.be/abc"})
        assert limited.status_code == 429
        assert int(limited.headers["retry-after"]) > 0


def test_global_rate_limit_ignores_spoofed_ips(make_client):
    with make_client(global_limit_per_hour=2) as client:
        for i in range(2):
            headers = {"X-Forwarded-For": f"203.0.113.{i}"}
            assert client.post("/api/jobs", json={"url": "https://youtu.be/abc"}, headers=headers).status_code == 202
        headers = {"X-Forwarded-For": "203.0.113.99"}
        assert client.post("/api/jobs", json={"url": "https://youtu.be/abc"}, headers=headers).status_code == 429


def test_telegram_webhook_disabled(make_client):
    with make_client() as client:
        assert client.post("/telegram/webhook", json={}).status_code == 404
