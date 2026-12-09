from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configurazione centralizzata letta da variabili d'ambiente."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    env: Literal["production", "dev", "test"] = "production"
    app_name: str = "FleetBook"
    org_name: str = "Servizio Civile Universale"
    project_name: str = "Gestione Flotta Volontari"
    secret_key: str = "change-me-in-production"

    database_url: str = "sqlite:///./data/fleet.db"
    data_dir: str = "./data"
    media_dir: str = ""
    tz: str = "Europe/Rome"

    cf_access_team_domain: str = ""
    cf_access_aud: str = ""

    max_upload_size: int = 10 * 1024 * 1024  # 10 MB
    mock_user_email: str = ""

    telegram_bot_token: str = ""
    telegram_chat_ID: str = ""
    vapid_public_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:admin@fleetbook.local"

    backup_retention_days: int = 30
    forgotten_trip_hours: int = 12

    @field_validator("env", mode="before")
    @classmethod
    def _normalize_env(cls, v: str) -> str:
        val = (v or "production").strip().lower()
        if val not in {"production", "dev", "test"}:
            raise ValueError("ENV deve essere 'production', 'dev' o 'test'")
        return val

    @field_validator("cf_access_team_domain", mode="before")
    @classmethod
    def _normalize_team_domain(cls, v: str) -> str:
        val = (v or "").strip()
        val = val.removeprefix("https://").removeprefix("http://").rstrip("/")
        return val

    @field_validator("mock_user_email", mode="before")
    @classmethod
    def _normalize_mock_email(cls, v: str) -> str:
        return (v or "").strip().lower()

    @property
    def telegram_chat_id(self) -> str:
        return self.telegram_chat_ID

    @property
    def is_dev(self) -> bool:
        return self.env == "dev"

    @property
    def is_test(self) -> bool:
        return self.env == "test"

    @property
    def is_prod(self) -> bool:
        return self.env == "production"

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir).resolve()

    @property
    def uploads_dir(self) -> Path:
        path = Path(self.media_dir).resolve() if self.media_dir.strip() else (self.data_path / "uploads")
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def backups_dir(self) -> Path:
        path = self.data_path / "backups"
        path.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache
def get_settings() -> Settings:
    return Settings()
