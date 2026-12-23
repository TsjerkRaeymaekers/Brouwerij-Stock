from decimal import Decimal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "sqlite:///./brouwerij.db"
    app_name: str = "Brouwerij Stock"
    default_overfill_percent: Decimal = Decimal("20")
    default_headspace_percent: Decimal = Decimal("30")
    app_secret_key: str = ""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
