from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Server
    host: str = "127.0.0.1"
    port: int = 8082
    log_file: str = "proxy.log"

    # Provider — any OpenAI-compatible API (NIM, DeepSeek, Groq, OpenRouter, Ollama, …)
    # Set to "anthropic" to use a provider that speaks Anthropic's native Messages API
    # (vLLM, OpenCode Go, OpenRouter Anthropic endpoints). Requests/responses pass through
    # untouched; the translation layer is skipped. Default: "openai".
    provider_api_format: str = "openai"
    provider_api_key: str = ""
    provider_model: str = "meta/llama-3.3-70b-instruct"
    # Optional: route Claude Code's cheap background requests (haiku-class) here.
    # Empty means use provider_model for all traffic.
    provider_model_background: str = ""
    provider_base_url: str = "https://integrate.api.nvidia.com/v1"
    provider_max_tokens: int = 32768
    provider_temperature: float = 1.0
    provider_top_p: float = 1.0

    # Retry transient provider failures (429 and 5xx). Set max_retries to 0 to disable.
    provider_max_retries: int = 3
    provider_retry_base_delay: float = 0.5

    # Request optimizations -- avoid burning provider quota on Claude Code housekeeping calls
    provider_disable_tool_choice: bool = False

    # Request optimizations — avoid burning provider quota on Claude Code housekeeping calls
    skip_quota_probes: bool = True
    skip_title_generation: bool = True
    skip_suggestion_mode: bool = True
    mock_prefix_detection: bool = True
    mock_filepath_extraction: bool = True

    # Telegram (optional)
    telegram_bot_token: str = ""
    telegram_allowed_user_id: int | None = None

    # CLI sessions (used by Telegram integration)
    claude_workspace: str = "./workspace"
    max_cli_sessions: int = 5


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def clear_settings_cache():
    get_settings.cache_clear()
