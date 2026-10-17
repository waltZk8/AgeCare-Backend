"""
Configuración centralizada de la aplicación.

Todos los valores se leen de variables de entorno (o de un archivo .env en
desarrollo local) usando pydantic-settings. Nada de configuración sensible
queda hardcodeada en el código: en Azure esto se resuelve inyectando las
variables desde Azure Key Vault / App Service Configuration, tal como indica
la Guía de Instalación y Despliegue.
"""
from functools import lru_cache

from pydantic import Field, SecretStr, EmailStr, HttpUrl, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Aplicación ---
    app_name: str = "AgeCare API"
    api_v1_prefix: str = "/api/v1"
    environment: str = "development"  # development | staging | production
    debug: bool = False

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

    ai_enabled: bool = False
    ai_model: str = ""
    ai_timeout_seconds: int = Field(default=60, ge=10, le=120)
    nvidia_api_key: str = ""
    # Render Free bloquea los puertos SMTP habituales; correo vía HTTPS.
    email_enabled: bool = False
    brevo_api_key: SecretStr = SecretStr("")
    email_from: EmailStr | None = None
    # Simulación voluntaria sin red. Spike requiere acceso ya autorizado sin costo.
    wearable_simulation_enabled: bool = True
    wearable_spike_enabled: bool = False
    spike_application_id: int = Field(default=0, ge=0)
    spike_hmac_key: SecretStr = SecretStr("")
    app_public_url: HttpUrl = "https://agecarevercelmvp.vercel.app"

    @field_validator("app_public_url")
    @classmethod
    def public_origin_only(cls, value):
        if value.scheme != "https" or value.username or value.password or value.query or value.fragment or value.path not in (None,"/"):
            raise ValueError("APP_PUBLIC_URL debe ser un origen HTTPS sin ruta ni credenciales")
        return value

    # --- CORS (web app / web admin futuras) ---
    cors_origins: list[str] = ["https://localhost"]  # ajustar en producción a dominios reales


@lru_cache
def get_settings() -> Settings:
    """Settings como singleton cacheado (evita releer el entorno en cada request)."""
    return Settings()
