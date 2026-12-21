"""GeminiProvider retry/fallback logic, tested with a stub client (no network)."""

from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app import llm
from app.config import get_settings


class Out(BaseModel):
    value: str


class StubModels:
    def __init__(self, failures):
        self.failures = failures  # model name -> list of exceptions to raise first
        self.calls = []

    def generate_content(self, model, contents, config):
        self.calls.append(model)
        errors = self.failures.get(model, [])
        if errors:
            raise errors.pop(0)
        return SimpleNamespace(text='{"value": "ok from %s"}' % model)


def make_provider(monkeypatch, failures):
    settings = get_settings()
    monkeypatch.setattr(settings, "gemini_chat_model", "main-model")
    monkeypatch.setattr(settings, "gemini_fallback_models", "backup-model")
    monkeypatch.setattr(settings, "gemini_max_retries", 1)
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)
    provider = llm.GeminiProvider.__new__(llm.GeminiProvider)
    provider._settings = settings
    provider._client = SimpleNamespace(models=StubModels(failures))
    return provider


def test_retries_then_falls_back_on_overload(monkeypatch):
    overloaded = lambda: Exception("503 UNAVAILABLE high demand")  # noqa: E731
    provider = make_provider(monkeypatch, {"main-model": [overloaded(), overloaded()]})
    result = provider.generate_json("t", "s", "p", Out)
    assert result == {"value": "ok from backup-model"}
    assert provider._client.models.calls == ["main-model", "main-model", "backup-model"]


def test_permanent_error_is_not_retried(monkeypatch):
    provider = make_provider(monkeypatch, {"main-model": [Exception("400 INVALID_ARGUMENT bad request")]})
    with pytest.raises(llm.LLMError):
        provider.generate_json("t", "s", "p", Out)
    assert provider._client.models.calls == ["main-model"]


def test_unknown_model_skips_to_fallback(monkeypatch):
    provider = make_provider(monkeypatch, {"main-model": [Exception("404 NOT_FOUND model")]})
    assert provider.generate_json("t", "s", "p", Out)["value"] == "ok from backup-model"
