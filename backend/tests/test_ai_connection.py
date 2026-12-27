"""Deterministic unit tests for AI provider configuration without network or .env (PR-01)."""

from backend.ai.config import (
    COMPLEX_MODEL,
    DEFAULT_MODEL,
    MODEL_CARDS,
    get_complex_model,
    get_fast_model,
)


def test_ai_config_default_and_complex_models_are_registered(monkeypatch):
    monkeypatch.delenv("GROQ_FAST_MODEL", raising=False)
    monkeypatch.delenv("GROQ_COMPLEX_MODEL", raising=False)
    assert get_fast_model() == DEFAULT_MODEL
    assert get_complex_model() == COMPLEX_MODEL
    assert DEFAULT_MODEL in MODEL_CARDS
    assert COMPLEX_MODEL in MODEL_CARDS


def test_ai_config_env_overrides_are_respected(monkeypatch):
    monkeypatch.setenv("GROQ_FAST_MODEL", "llama-3.1-8b-instant")
    monkeypatch.setenv("GROQ_COMPLEX_MODEL", "llama-3.3-70b-versatile")
    assert get_fast_model() == "llama-3.1-8b-instant"
    assert get_complex_model() == "llama-3.3-70b-versatile"
