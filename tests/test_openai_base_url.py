"""OpenAI base URL configuration (OPENAI_BASE_URL).

The OpenAI SDK clients for extraction, NL answers, and embeddings must
honour ``settings.openai_base_url`` so any OpenAI-compatible endpoint
(OpenRouter, Ollama, LM Studio, vLLM) can be used without code changes.
"""

from __future__ import annotations

import openai
import pytest

from app.core.config import Settings
from app.extraction.openai_provider import OpenAIExtractionProvider
from app.providers.openai_embedding_provider import OpenAIEmbeddingProvider
from app.providers.openai_provider import OpenAINaturalLanguageAnswerProvider

DEFAULT_BASE_URL = "https://api.openai.com/v1"


class _FakeOpenAI:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def _patch_openai(monkeypatch, captured):
    def fake_openai(**kwargs):
        captured.update(kwargs)
        return _FakeOpenAI()

    monkeypatch.setattr(openai, "OpenAI", fake_openai)


class TestOpenAIBaseUrlSetting:
    def test_default_base_url_is_openai(self):
        settings = Settings()
        assert settings.openai_base_url == DEFAULT_BASE_URL

    def test_empty_base_url_rejected(self):
        with pytest.raises(ValueError):
            Settings(openai_base_url="   ")


class TestExtractionProviderBaseUrl:
    def test_client_uses_configured_base_url(self, monkeypatch):
        from app.core.config import settings

        captured = {}
        _patch_openai(monkeypatch, captured)
        monkeypatch.setattr(settings, "openai_api_key", "test-key")
        monkeypatch.setattr(settings, "openai_base_url", "https://openrouter.ai/api/v1")
        provider = OpenAIExtractionProvider(model="m")
        provider._get_client()
        assert captured["base_url"] == "https://openrouter.ai/api/v1"
        assert captured["api_key"] == "test-key"


class TestNLProviderBaseUrl:
    def test_client_uses_configured_base_url(self, monkeypatch):
        from app.core.config import settings

        captured = {}
        _patch_openai(monkeypatch, captured)
        monkeypatch.setattr(settings, "openai_api_key", "test-key")
        monkeypatch.setattr(settings, "openai_base_url", "https://openrouter.ai/api/v1")
        provider = OpenAINaturalLanguageAnswerProvider(model="m")
        provider._get_client()
        assert captured["base_url"] == "https://openrouter.ai/api/v1"


class TestEmbeddingProviderBaseUrl:
    def test_client_uses_configured_base_url(self, monkeypatch):
        captured = {}
        _patch_openai(monkeypatch, captured)
        from app.core.config import settings

        monkeypatch.setattr(settings, "openai_base_url", "https://openrouter.ai/api/v1")
        provider = OpenAIEmbeddingProvider(api_key="test-key")
        provider._get_client()
        assert captured["base_url"] == "https://openrouter.ai/api/v1"
        assert captured["api_key"] == "test-key"
