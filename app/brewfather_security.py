import os

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from app.config import settings
from app.errors import BusinessRuleError
from app.models import AppSetting, utc_now

_BREWFATHER_USER_SETTING = "brewfather.user_id"
_BREWFATHER_KEY_SETTING = "brewfather.api_key"
_BREWFATHER_FOLDER_SETTING = "brewfather.folder"
BREWFATHER_FOLDER_MASTERS = "Masters"
_BREWFATHER_FOLDER_ALIASES = {
    "Master": BREWFATHER_FOLDER_MASTERS,
    BREWFATHER_FOLDER_MASTERS: BREWFATHER_FOLDER_MASTERS,
}


def _fernet() -> Fernet:
    key = os.getenv("APP_SECRET_KEY") or settings.app_secret_key
    if not key:
        raise BusinessRuleError(
            "BREWFATHER_SECRET_KEY_REQUIRED",
            "Zet APP_SECRET_KEY als environmentvariabele om Brewfather-inloggegevens te beveiligen",
        )
    try:
        return Fernet(key.encode("utf-8"))
    except ValueError as exc:
        raise BusinessRuleError(
            "BREWFATHER_SECRET_KEY_INVALID",
            "APP_SECRET_KEY moet een geldige Fernet-sleutel zijn",
        ) from exc


def _encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def _decrypt(setting: AppSetting | None) -> str | None:
    if setting is None or setting.data_type != "secret_encrypted":
        return None
    try:
        return _fernet().decrypt(setting.value.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, BusinessRuleError):
        return None


def connection_info(db: Session) -> dict:
    user = db.query(AppSetting).filter_by(key=_BREWFATHER_USER_SETTING).first()
    api_key = db.query(AppSetting).filter_by(key=_BREWFATHER_KEY_SETTING).first()
    folder = db.query(AppSetting).filter_by(key=_BREWFATHER_FOLDER_SETTING).first()
    return {
        "brewfather_configured": bool(user and user.value and _decrypt(api_key)),
        "brewfather_user_id": user.value if user else "",
        "brewfather_folder": _BREWFATHER_FOLDER_ALIASES.get(
            folder.value if folder else "",
            BREWFATHER_FOLDER_MASTERS,
        ),
    }


def get_credentials(db: Session) -> tuple[str, str] | None:
    user = db.query(AppSetting).filter_by(key=_BREWFATHER_USER_SETTING).first()
    api_key = db.query(AppSetting).filter_by(key=_BREWFATHER_KEY_SETTING).first()
    decrypted_key = _decrypt(api_key)
    if not user or not user.value or not decrypted_key:
        return None
    return user.value, decrypted_key


def save_credentials(
    db: Session,
    user_id: str,
    api_key: str | None = None,
    folder: str = BREWFATHER_FOLDER_MASTERS,
) -> None:
    user_id = (user_id or "").strip()
    api_key = (api_key or "").strip()
    folder = (folder or "").strip()
    existing_user = db.query(AppSetting).filter_by(key=_BREWFATHER_USER_SETTING).first()
    existing_key = db.query(AppSetting).filter_by(key=_BREWFATHER_KEY_SETTING).first()
    existing_folder = db.query(AppSetting).filter_by(key=_BREWFATHER_FOLDER_SETTING).first()
    if not user_id:
        raise BusinessRuleError("BREWFATHER_USER_REQUIRED", "Brewfather UserID is verplicht")
    if folder != BREWFATHER_FOLDER_MASTERS:
        raise BusinessRuleError(
            "BREWFATHER_FOLDER_INVALID",
            "Alleen de Brewfather-map Masters is toegestaan",
        )
    if not api_key and (
        existing_key is None
        or existing_key.data_type != "secret_encrypted"
        or not _decrypt(existing_key)
    ):
        raise BusinessRuleError(
            "BREWFATHER_API_KEY_REQUIRED",
            "Voer de Brewfather API key opnieuw in om hem versleuteld op te slaan",
        )
    if len(user_id) > 200 or (api_key and len(api_key) > 200):
        raise BusinessRuleError("BREWFATHER_CREDENTIALS_INVALID", "Brewfather-inloggegevens zijn te lang")
    if existing_user is None:
        existing_user = AppSetting(key=_BREWFATHER_USER_SETTING, value=user_id, data_type="string")
        db.add(existing_user)
    else:
        existing_user.value = user_id
        existing_user.data_type = "string"
    if api_key:
        encrypted_key = _encrypt(api_key)
        if existing_key is None:
            existing_key = AppSetting(
                key=_BREWFATHER_KEY_SETTING,
                value=encrypted_key,
                data_type="secret_encrypted",
            )
            db.add(existing_key)
        else:
            existing_key.value = encrypted_key
            existing_key.data_type = "secret_encrypted"
    if existing_folder is None:
        existing_folder = AppSetting(
            key=_BREWFATHER_FOLDER_SETTING,
            value=BREWFATHER_FOLDER_MASTERS,
            data_type="string",
        )
        db.add(existing_folder)
    else:
        existing_folder.value = BREWFATHER_FOLDER_MASTERS
        existing_folder.data_type = "string"
    existing_user.updated_at = utc_now()
    if existing_key is not None:
        existing_key.updated_at = utc_now()
    existing_folder.updated_at = utc_now()
    db.commit()
