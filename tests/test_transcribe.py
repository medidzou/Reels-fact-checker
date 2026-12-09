from types import SimpleNamespace

import pytest

from app import transcribe as tr
from app.errors import UserError


class FakeGroq:
    def __init__(self, texts, language="french", missing_models=()):
        self.texts = list(texts)
        self.language = language
        self.missing = set(missing_models)
        self.calls = []
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self.create))

    def create(self, *, model, file, **kwargs):
        self.calls.append(model)
        if model in self.missing:
            raise RuntimeError(f"The model `{model}` does not exist")
        return SimpleNamespace(text=self.texts.pop(0), language=self.language)


class FakeGemini:
    def __init__(self, payloads, failing_models=()):
        self.payloads = list(payloads)
        self.failing = set(failing_models)
        self.calls = []
        self.models = SimpleNamespace(generate_content=self.generate)

    def generate(self, *, model, contents, config):
        self.calls.append(model)
        if model in self.failing:
            raise RuntimeError("429 quota")
        return SimpleNamespace(text=self.payloads.pop(0))


@pytest.fixture
def chunks(tmp_path):
    paths = []
    for i in range(2):
        path = tmp_path / f"chunk_{i:03d}.mp3"
        path.write_bytes(b"mp3")
        paths.append(str(path))
    return paths


def test_groq_joins_chunks_and_maps_language(chunks, settings):
    client = FakeGroq([" Première partie. ", "Deuxième partie."])
    result = tr.transcribe_groq(chunks, settings, client=client)
    assert result.text == "Première partie.\n\nDeuxième partie."
    assert result.language == "fr"
    assert result.engine == "whisper"


def test_groq_skips_missing_model(chunks, settings):
    client = FakeGroq(["a", "b"], missing_models={"whisper-large-v3-turbo"})
    tr.transcribe_groq(chunks, settings, client=client)
    assert client.calls == ["whisper-large-v3-turbo", "whisper-large-v3", "whisper-large-v3-turbo", "whisper-large-v3"]


def test_whisper_silence_hallucination_is_dropped(chunks, settings):
    client = FakeGroq(["Sous-titres réalisés par la communauté d'Amara.org", "Merci."])
    assert tr.transcribe_groq(chunks, settings, client=client).text == ""


def test_gemini_structured_output(chunks, settings):
    client = FakeGemini(['{"language": "fr", "transcript": "Bonjour."}', '```json\n{"language":"fr","transcript":"Au revoir."}\n```'])
    result = tr.transcribe_gemini(chunks, settings, client=client)
    assert result.text == "Bonjour.\n\nAu revoir."
    assert result.language == "fr"
    assert result.engine == "gemini"


def test_gemini_falls_back_to_next_model(chunks, settings):
    client = FakeGemini(['{"language":"en","transcript":"hi"}', '{"language":"en","transcript":"there"}'],
                        failing_models={"gemini-3.5-flash-lite"})
    result = tr.transcribe_gemini(chunks[:1], settings, client=client)
    assert client.calls == ["gemini-3.5-flash-lite", "gemini-3.5-flash"]
    assert result.text == "hi"


def test_transcribe_falls_back_from_groq_to_gemini(chunks, settings, monkeypatch):
    def broken_groq(paths, s):
        raise RuntimeError("rate limit")

    monkeypatch.setattr(tr, "transcribe_groq", broken_groq)
    monkeypatch.setattr(tr, "transcribe_gemini", lambda paths, s: tr.Transcript("ok", "fr", "gemini"))
    assert tr.transcribe(chunks, settings).engine == "gemini"


def test_transcribe_without_keys(chunks, settings):
    settings.groq_api_key = ""
    settings.gemini_api_key = ""
    with pytest.raises(UserError, match="GROQ_API_KEY"):
        tr.transcribe(chunks, settings)


def test_transcribe_all_engines_fail(chunks, settings, monkeypatch):
    def broken(paths, s):
        raise RuntimeError("down")

    monkeypatch.setattr(tr, "transcribe_groq", broken)
    monkeypatch.setattr(tr, "transcribe_gemini", broken)
    with pytest.raises(UserError, match="Réessaie"):
        tr.transcribe(chunks, settings)
