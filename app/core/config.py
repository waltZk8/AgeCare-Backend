"""
Configuración centralizada de la aplicación.

Todos los valores se leen de variables de entorno (o de un archivo .env en
desarrollo local) usando pydantic-settings. Nada de configuración sensible
queda hardcodeada en el código: en Azure esto se resuelve inyectando las
variables desde Azure Key Vault / App Service Configuration, tal como indica
la Guía de Instalación y Despliegue.
"""
from functools import lru_cache
import re
from typing import Annotated

from pydantic import (
    BeforeValidator, EmailStr, Field, HttpUrl, SecretStr, ValidationError,
    field_validator, model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.news_urls import canonical_source_url

DEFAULT_NEWS_FEEDS = ",".join((
    "https://www.goodnewsnetwork.org/feed/",
    "https://theconversation.com/es/ciencia/articles.atom",
    "https://ciencia.nasa.gov/feed/",
    "https://www.optimistdaily.com/feed/",
    "https://www.sciencedaily.com/rss/space_time.xml",
))


class WearableSimulatorSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    wearable_simulator_enabled: Annotated[bool, BeforeValidator(lambda value: value or False)] = False


class Settings(WearableSimulatorSettings):
    # --- Aplicación ---
    app_name: str = "AgeCare API"
    api_v1_prefix: str = "/api/v1"
    environment: str = "development"  # development | staging | production
    debug: bool = False
    dose_alerts_enabled: bool = True
    clinical_alerts_enabled: bool = True
    dose_alert_tolerance_minutes: int = Field(default=60, ge=0, le=525600)
    dose_alert_max_age_hours: int = Field(default=24, ge=1, le=8760)
    dose_alert_poll_seconds: int = Field(default=60, ge=10, le=3600)
    support_bridge_key: SecretStr = SecretStr("")
    console_integration_enabled: bool = False
    console_sync_interval_seconds: int = Field(default=300, ge=60)
    console_base_url: str = ""
    admin_integration_token: SecretStr = SecretStr("")
    admin_app_notify_token: SecretStr = SecretStr("")
    admin_rate_limit_per_minute: int = Field(default=120, ge=1)
    news_bridge_key: SecretStr = SecretStr("")
    news_ingest_enabled: Annotated[bool, BeforeValidator(lambda value: value or False)] = False
    news_auto_publish: Annotated[bool, BeforeValidator(lambda v: True if isinstance(v, str) and not v.strip() else v)] = True
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = ""
    gemini_fallback_model: str = ""
    news_rss_feeds: str = DEFAULT_NEWS_FEEDS
    news_ingest_interval_hours: int = Field(default=12, ge=1)
    news_ingest_batch_size: int = Field(default=5, ge=1, le=50)
    news_ingest_daily_cap: int = Field(default=10, ge=1)
    elder_pairing_enabled: bool = True
    elder_pairing_ttl_minutes: int = Field(default=15, ge=1)
    elder_pairing_trust_forwarded_for: bool = False
    pairing_pepper: SecretStr = SecretStr("")
    spike_enabled: Annotated[bool, BeforeValidator(lambda value: value or False)] = False
    spike_app_id: Annotated[
        int | None, BeforeValidator(lambda value: None if value == "" else value)
    ] = Field(default=None, gt=0)
    spike_api_key: SecretStr = SecretStr("")
    spike_webhook_secret: SecretStr = SecretStr("")
    spike_api_base_url: str = ""
    consent_policy_version: str = Field(default="", max_length=64)

    @field_validator("console_base_url")
    @classmethod
    def validate_console_origin(cls, value: str) -> str:
        if not value.strip():
            return ""
        try:
            url = HttpUrl(value.strip())
            if (url.scheme == "https" and url.username is None and url.password is None
                    and url.path in (None, "/") and url.query is None and url.fragment is None
                    and "@" not in value):
                return str(url).rstrip("/")
        except ValueError:
            pass
        raise ValidationError.from_exception_data("Settings", [{
            "type": "value_error", "loc": (), "input": None,
            "ctx": {"error": ValueError("CONSOLE_BASE_URL requiere un origen HTTPS sin credenciales")},
        }], hide_input=True)

    @field_validator("pairing_pepper")
    @classmethod
    def validate_pairing_pepper(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value().strip()
        if secret and len(secret) < 32:
            raise ValidationError.from_exception_data("Settings", [{
                "type": "value_error",
                "loc": ("PAIRING_PEPPER",),
                "input": None,
                "ctx": {"error": ValueError("PAIRING_PEPPER debe tener al menos 32 caracteres")},
            }], hide_input=True)
        return SecretStr(secret)

    @field_validator("consent_policy_version", mode="before")
    @classmethod
    def normalize_consent_policy_version(cls, value):
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_spike(self):
        if not self.spike_enabled:
            return self

        missing = []
        if self.spike_app_id is None:
            missing.append("SPIKE_APP_ID")
        if len(self.spike_api_key.get_secret_value().strip()) < 16:
            missing.append("SPIKE_API_KEY (mínimo 16 caracteres)")
        if len(self.spike_webhook_secret.get_secret_value().strip()) < 32:
            missing.append("SPIKE_WEBHOOK_SECRET (mínimo 32 caracteres)")
        try:
            url = HttpUrl(self.spike_api_base_url)
            secure_url = url.scheme == "https" and not (
                url.username or url.password or url.query is not None or url.fragment is not None
            )
        except ValueError:
            secure_url = False
        if not secure_url:
            missing.append("SPIKE_API_BASE_URL (HTTPS sin credenciales, consulta ni fragmento)")
        if self.db_echo:
            missing.append("DB_ECHO=false (protección de datos de salud)")
        if missing:
            # Un error de modelo puede incluir todas las variables de entrada.
            raise ValidationError.from_exception_data("Settings", [{
                "type": "value_error",
                "loc": ("SPIKE_ENABLED",),
                "input": None,
                "ctx": {"error": ValueError("Spike requiere " + ", ".join(missing))},
            }], hide_input=True)
        self.spike_api_base_url = str(url)
        return self

    @field_validator("news_rss_feeds")
    @classmethod
    def validate_rss_feeds(cls, value: str) -> str:
        feeds = (value.strip() or DEFAULT_NEWS_FEEDS).split(",")
        try:
            if len(feeds) > 10:
                raise ValueError
            return ",".join(dict.fromkeys(canonical_source_url(feed.strip()) for feed in feeds))
        except ValueError:
            raise ValidationError.from_exception_data("Settings", [{
                "type": "value_error", "loc": (), "input": None,
                "ctx": {"error": ValueError("NEWS_RSS_FEEDS requiere hasta 10 fuentes HTTPS públicas")},
            }], hide_input=True) from None

    @field_validator("gemini_api_key", "gemini_model", "gemini_fallback_model", mode="before")
    @classmethod
    def normalize_gemini_setting(cls, value):
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if not isinstance(value, str):
            return value
        value = value.strip()
        if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
            return value[1:-1].strip()
        return value

    @model_validator(mode="after")
    def validate_news_ingest(self):
        self.gemini_fallback_model = self.gemini_fallback_model or "gemini-3.8-flash"
        if self.news_ingest_enabled:
            missing = []
            if not re.fullmatch(r"[A-Za-z0-9._~-]{16,}", self.gemini_api_key.get_secret_value()):
                missing.append("GEMINI_API_KEY válida")
            for name in ("gemini_model", "gemini_fallback_model"):
                if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,127}", getattr(self, name)):
                    missing.append(f"{name.upper()} (identificador simple)")
            if self.db_echo:
                missing.append("DB_ECHO=false")
            if missing:
                raise ValidationError.from_exception_data("Settings", [{
                    "type": "value_error", "loc": ("NEWS_INGEST_ENABLED",), "input": None,
                    "ctx": {"error": ValueError("La ingesta requiere " + ", ".join(missing))},
                }], hide_input=True)
        return self

    @field_validator("news_bridge_key")
    @classmethod
    def validate_news_bridge_key(cls, value):
        if value.get_secret_value() and len(value.get_secret_value()) < 32:
            raise ValueError("NEWS_BRIDGE_KEY debe tener al menos 32 caracteres")
        return value

    terms_version: str = Field(default="", max_length=64)
    terms_url: HttpUrl | None = None

    @field_validator("terms_url")
    @classmethod
    def secure_terms_url(cls, value):
        if value is not None and (value.scheme != "https" or value.username or value.password):
            raise ValueError("TERMS_URL debe usar HTTPS sin credenciales")
        return value

    # --- Base de datos ---
    # Formato async de SQLAlchemy: postgresql+asyncpg://user:pass@host:port/db
    database_url: str
    database_ssl: bool = True
    db_echo: bool = False  # True para loguear cada SQL emitido (debug local)

    # --- Seguridad / JWT ---
    # HS256 para el MVP (ver sección 2.2 de la Especificación de Endpoints).
    # En producción este secreto DEBE venir de Azure Key Vault, nunca de un
    # valor por defecto en el código. Es obligatorio configurarlo en el servidor.
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 30
    # 32 bytes en base64. Vacía = archivos sin cifrado propio. No perderla.
    file_encryption_key: SecretStr = SecretStr("")

    ai_enabled: bool = False
    ai_model: str = ""
    ai_timeout_seconds: int = Field(default=60, ge=10, le=120)
    nvidia_api_key: str = ""
    # Render Free bloquea los puertos SMTP habituales; correo vía HTTPS.
    email_enabled: bool = False
    brevo_api_key: SecretStr = SecretStr("")
    email_from: EmailStr | None = None
    fcm_service_account_json: SecretStr = SecretStr("")
    push_enabled: bool = False
    push_public_key: str = ''
    push_private_key: SecretStr = SecretStr('')
    push_subject: str = ""

    # --- CORS (web app / web admin futuras) ---
    cors_origins: list[str] = ["https://localhost"]  # ajustar en producción a dominios reales


@lru_cache
def get_settings() -> Settings:
    """Settings como singleton cacheado (evita releer el entorno en cada request)."""
    return Settings()
