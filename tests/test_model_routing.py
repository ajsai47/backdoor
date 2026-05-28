"""Per-model tier routing: background (haiku-class) vs main model."""

from src.proxy.config import Settings
from src.proxy.models import MessagesRequest
from src.proxy.translate import build_nim_payload, _resolve_model


def _settings(**overrides) -> Settings:
    base = dict(provider_model="main-model")
    base.update(overrides)
    return Settings(**base)


def _req(model: str) -> MessagesRequest:
    return MessagesRequest(model=model, messages=[{"role": "user", "content": "hi"}])


def test_background_model_routes_haiku_class():
    s = _settings(provider_model_background="cheap-model")
    assert _resolve_model("claude-3-5-haiku-20241022", s) == "cheap-model"
    # Case-insensitive on the model name.
    assert _resolve_model("Claude-Haiku-4", s) == "cheap-model"


def test_main_model_routes_non_haiku():
    s = _settings(provider_model_background="cheap-model")
    assert _resolve_model("claude-opus-4", s) == "main-model"
    assert _resolve_model("claude-sonnet-4-5", s) == "main-model"


def test_empty_background_uses_main_for_everything():
    s = _settings(provider_model_background="")
    assert _resolve_model("claude-3-5-haiku-20241022", s) == "main-model"
    assert _resolve_model("claude-opus-4", s) == "main-model"


def test_build_payload_picks_resolved_model():
    s = _settings(provider_model_background="cheap-model")
    assert build_nim_payload(_req("claude-3-5-haiku-20241022"), s)["model"] == "cheap-model"
    assert build_nim_payload(_req("claude-opus-4"), s)["model"] == "main-model"


def test_build_payload_default_unchanged_without_background():
    s = _settings()  # provider_model_background defaults to ""
    assert build_nim_payload(_req("claude-3-5-haiku-20241022"), s)["model"] == "main-model"
