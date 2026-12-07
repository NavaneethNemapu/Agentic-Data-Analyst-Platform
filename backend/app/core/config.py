from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_SECRET_PLACEHOLDERS = {
    "",
    "replace-this-in-production",
    "your-secret-key-here",
    "secret-major-project-key",
    "agentic-secret-key-fallback",
}


class Settings(BaseSettings):
    PROJECT_NAME: str = "Agentic AI Data Analyst Assistant"
    
    # LLM Settings (options: auto, groq, ollama, openai, anthropic, gemini)
    DEFAULT_LLM_PROVIDER: str = "auto"
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    GROQ_API_KEY: str | None = None
    GROQ_MODEL: str = "openai/gpt-oss-120b"
    SAMBANOVA_API_KEY: str | None = None
    OPENAI_API_KEY: str | None = None
    OPENAI_BASE_URL: str | None = None
    ANTHROPIC_API_KEY: str | None = None
    GEMINI_API_KEY: str | None = None

    # Per-Agent Heterogeneous Provider & Model Routing
    SCHEMA_LINKER_PROVIDER: str | None = None
    SCHEMA_LINKER_MODEL: str | None = None

    QUERY_PLANNER_PROVIDER: str | None = None
    QUERY_PLANNER_MODEL: str | None = None

    SQL_GENERATOR_PROVIDER: str | None = None
    SQL_GENERATOR_MODEL: str | None = None

    VALIDATOR_PROVIDER: str | None = None
    VALIDATOR_MODEL: str | None = None

    # Pipeline & Context Defaults
    PIPELINE_VERSION: str = "v2"
    SCHEMA_PRUNE_TOKEN_BUDGET: int = 2000
    DEFAULT_NUM_CTX: int = 8192

    # Database
    TARGET_DB_URL: str = "sqlite:///./data/target.db"
    SYSTEM_DB_URL: str = "sqlite:///./data/system.db"

    # Redis/Celery
    REDIS_URL: str = "redis://localhost:6379/0"

    # Security (required; no insecure default)
    SECRET_KEY: str

    @field_validator("SECRET_KEY")
    @classmethod
    def validate_secret_key(cls, value: str) -> str:
        cleaned = (value or "").strip()
        if cleaned.lower() in _INSECURE_SECRET_PLACEHOLDERS or len(cleaned) < 16:
            raise ValueError(
                "SECRET_KEY must be set to a strong random string (at least 16 characters, not a placeholder)."
            )
        return cleaned

    model_config = SettingsConfigDict(env_file=".env", env_ignore_empty=True, extra="ignore")

settings = Settings()
