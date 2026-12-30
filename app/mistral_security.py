import os

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from app.config import settings
from app.errors import BusinessRuleError
from app.models import AppSetting, utc_now

_MISTRAL_KEY_SETTING = "mistral.api_key"


def _fernet() -> Fernet:
    key = os.getenv("APP_SECRET_KEY") or settings.app_secret_key
    if not key:
        raise BusinessRuleError(
            "MISTRAL_SECRET_KEY_REQUIRED",
            "Zet APP_SECRET_KEY als environmentvariabele om de Mistral API-sleutel te beveiligen",
        )
    try:
        return Fernet(key.encode("utf-8"))
    except ValueError as exc:
        raise BusinessRuleError(
            "MISTRAL_SECRET_KEY_INVALID",
            "APP_SECRET_KEY moet een geldige Fernet-sleutel zijn",
        ) from exc


def _encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def _decrypt(setting: AppSetting | None) -> str | None:
    if setting is None or setting.data_type != "secret_encrypted":
        return None
    try:
        return _fernet().decrypt(setting.value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError, BusinessRuleError):
        return None


def _environment_key() -> str:
    return (os.getenv("MISTRAL_API_KEY") or "").strip()


def get_api_key(db: Session) -> str | None:
    stored = _decrypt(db.query(AppSetting).filter_by(key=_MISTRAL_KEY_SETTING).first())
    return stored or _environment_key() or None


def connection_info(db: Session) -> dict:
    stored = _decrypt(db.query(AppSetting).filter_by(key=_MISTRAL_KEY_SETTING).first())
    environment = _environment_key()
    return {
        "mistral_configured": bool(stored or environment),
        "mistral_stored": bool(stored),
        "mistral_environment_configured": bool(environment),
    }


def save_api_key(db: Session, api_key: str | None) -> None:
    try:
        api_key = (api_key or "").strip()
        existing = db.query(AppSetting).filter_by(key=_MISTRAL_KEY_SETTING).first()
        if not api_key:
            if _decrypt(existing) or _environment_key():
                return
            raise BusinessRuleError(
                "MISTRAL_API_KEY_REQUIRED",
                "Voer een Mistral API key in",
            )
        if len(api_key) > 500:
            raise BusinessRuleError(
                "MISTRAL_API_KEY_TOO_LONG",
                "De Mistral API key is te lang",
            )
        encrypted = _encrypt(api_key)
        if existing is None:
            existing = AppSetting(
                key=_MISTRAL_KEY_SETTING,
                value=encrypted,
                data_type="secret_encrypted",
            )
            db.add(existing)
        else:
            existing.value = encrypted
            existing.data_type = "secret_encrypted"
        existing.updated_at = utc_now()
        db.commit()
    except BusinessRuleError:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise BusinessRuleError(
            "MISTRAL_SAVE_FAILED",
            "De Mistral API-sleutel kon niet worden opgeslagen",
        ) from exc
