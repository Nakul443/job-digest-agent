"""Application configuration loaded from environment variables and .env."""

"""
- Imports Pydantic/settings utilities and defines Settings with DATABASE_URL and LOG_LEVEL fields.
- Configures BaseSettings via model_config to read .env (UTF-8) and ignore extra environment variables.
- Runs validate_database_url on DATABASE_URL to reject empty or whitespace-only values.
- get_settings() instantiates Settings() to trigger env/file loading and validation.
- Catches ValidationError or ValueError and re-raises a clear missing-DATABASE_URL ValueError.
"""

from pydantic import ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env."""

    DATABASE_URL: str = ""
    LOG_LEVEL: str = "INFO"
    LOG_DIR: str = "./logs"
    GOOGLE_CLIENT_SECRETS_FILE: str | None = None
    TOKEN_ENCRYPTION_KEY: str | None = None
    OUTPUT_DIR: str = "./output"
    DATA_DIR: str = "./data"
    OLLAMA_HOST: str | None = None
    GEMINI_PACING_SECONDS: float = 4.5
    SMTP_USER: str | None = None
    SMTP_APP_PASSWORD: str | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("DATABASE_URL")  # rejects empty or whitespace-only string
    @classmethod
    def validate_database_url(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError(
                "Missing required configuration: DATABASE_URL must be set in environment or .env"
            )
        return v

    def validate_ingestor_settings(self) -> None:
        """Validate settings required specifically for the Gmail Ingestor."""
        if (
            not self.GOOGLE_CLIENT_SECRETS_FILE
            or not self.GOOGLE_CLIENT_SECRETS_FILE.strip()
        ):
            raise ValueError(
                "Missing required configuration for Ingestor: GOOGLE_CLIENT_SECRETS_FILE must be set in environment or .env"
            )
        if not self.TOKEN_ENCRYPTION_KEY or not self.TOKEN_ENCRYPTION_KEY.strip():
            raise ValueError(
                "Missing required configuration for Ingestor: TOKEN_ENCRYPTION_KEY must be set in environment or .env"
            )


def get_settings() -> Settings:
    """Load and return application settings, raising a clear error if DATABASE_URL is missing."""
    try:
        return Settings()
    except (ValidationError, ValueError) as err:
        raise ValueError(
            "Missing required configuration: DATABASE_URL must be set in environment or .env"
        ) from err
