"""Insert synthetic AgeCare fixtures, or start the local QA backend."""

import argparse
import asyncio
from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid4, uuid5

from dotenv import dotenv_values
from sqlalchemy import DateTime, bindparam, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


BACKEND = Path(__file__).resolve().parents[2]
LOCAL_ENV = BACKEND / ".env.localqa"
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
DB_NAME = "agecare_local_qa"
DEMO_PASSWORD = "AgeCareDemo27!Local"
ACCOUNTS = (
    ("familia.qa@example.com", "Familiar [DEMO]", "family"),
    ("cuidadora.qa@example.com", "Cuidadora [DEMO]", "caregiver"),
    ("adultomayor.qa@example.com", "Persona mayor [DEMO]", "elder"),
    ("medico.qa@example.com", "Profesional [DEMO]", "doctor"),
)
NEWS = (
    ("huerto", "Un huerto comunitario imaginario", "comunidad"),
    ("aves", "Un paseo ficticio para observar aves", "naturaleza"),
    ("lectura", "Un club de lectura imaginario", "cultura"),
    ("astronomia", "Un taller ficticio de astronom\u00eda", "ciencia"),
    ("mapa", "Un mapa accesible imaginario", "innovacion"),
)


def local_database_url(value: str, origin: str):
    try:
        url = make_url(value)
    except (ArgumentError, ValueError):
        raise SystemExit(f"DATABASE_URL inv\u00e1lida en {origin}.") from None
    if (url.get_backend_name() != "postgresql" or url.host not in LOCAL_HOSTS
            or {"host", "hostaddr"}.intersection(url.query)):
        raise SystemExit(f"DATABASE_URL debe apuntar a PostgreSQL local en {origin}.")
    return url


def check_config() -> None:
    if "DATABASE_URL" in os.environ:
        local_database_url(os.environ["DATABASE_URL"], "el entorno")
    for path in (BACKEND / ".env", LOCAL_ENV):
        if path.is_file():
            value = dotenv_values(path, interpolate=False).get("DATABASE_URL")
            if value is not None:
                local_database_url(value, path.name)


def configure_qa() -> None:
    if not LOCAL_ENV.is_file():
        raise SystemExit("Falta .env.localqa. Ejecuta run_local_qa.ps1.")
    values = dotenv_values(LOCAL_ENV, interpolate=False)
    url = local_database_url(values.get("DATABASE_URL") or "", LOCAL_ENV.name)
    jwt_secret = values.get("JWT_SECRET") or ""
    if (
        url.drivername != "postgresql+asyncpg"
        or url.port != 55440
        or url.database != DB_NAME
        or url.username != DB_NAME
        or url.query
        or not re.fullmatch(r"[0-9a-f]{64}", url.password or "")
        or values.get("DATABASE_SSL") != "false"
        or not re.fullmatch(r"[0-9a-f]{64}", jwt_secret)
    ):
        raise SystemExit("La configuraci\u00f3n no corresponde al contenedor AgeCare QA.")

    from app.core.config import Settings

    # Run from a directory without .env and drop all inherited app settings.
    for name in Settings.model_fields:
        os.environ.pop(name.upper(), None)
    os.environ.update(
        DATABASE_URL=values["DATABASE_URL"],
        DATABASE_SSL="false",
        JWT_SECRET=jwt_secret,
        PGSSLMODE="disable",
        ENVIRONMENT="localqa",
        TERMS_VERSION="DEMO-1",
        TERMS_URL="https://example.org/agecare-qa/terminos",
    )


def fixture_id(name: str):
    return uuid5(NAMESPACE_URL, f"https://example.org/agecare-qa/{name}")


async def seed() -> None:
    from app.core.database import AsyncSessionLocal, engine
    from app.core.security import hash_password
    from app.features.news import NewsInput
    from app.models import Patient, PatientMember, User
    from app.models.enums import RoleType

    patient_id = fixture_id("patient")
    password_hash = hash_password(DEMO_PASSWORD)
    now = datetime.now(timezone.utc)
    try:
        async with AsyncSessionLocal.begin() as db:
            await db.execute(insert(Patient).values(
                id=patient_id,
                full_name="Ficha ficticia [DEMO]",
                birth_date=date(1950, 1, 1),
            ).on_conflict_do_nothing(index_elements=["id"]))

            for email, name, role_name in ACCOUNTS:
                role = RoleType(role_name)
                user_id = fixture_id(email)
                await db.execute(insert(User).values(
                    id=user_id,
                    email=email,
                    full_name=name,
                    profile_role=role,
                    email_verified=True,
                    password_hash=password_hash,
                ).on_conflict_do_nothing(index_elements=["id"]))
                await db.execute(insert(PatientMember).values(
                    patient_id=patient_id,
                    user_id=user_id,
                    role=role,
                    is_owner=role == RoleType.FAMILY,
                ).on_conflict_do_nothing(index_elements=["patient_id", "user_id"]))

            # The real feed filters out is_test=true. These labeled fixtures
            # are published solely in the validated disposable QA database.
            news_insert = text(
                "INSERT INTO news_items (id,title,summary,source_name,source_url,"
                "published_at,category,locale,is_test,status,provider,approved_at) "
                "VALUES (:id,:title,:summary,:source_name,:source_url,:published_at,"
                ":category,:locale,:is_test,'published','manual',CURRENT_TIMESTAMP) "
                "ON CONFLICT (source_url) DO NOTHING"
            ).bindparams(bindparam("published_at", type_=DateTime(timezone=True)))
            for days, (slug, title, category) in enumerate(NEWS, start=1):
                item = NewsInput(
                    title=f"[DEMO] {title}",
                    summary="Contenido ficticio para verificar la pantalla de noticias de AgeCare.",
                    source_name="Demostraci\u00f3n local",
                    source_url=f"https://example.org/agecare-qa/noticias/{slug}",
                    published_at=now - timedelta(days=days),
                    category=category,
                    is_test=False,
                )
                await db.execute(news_insert, dict(id=uuid4(), **item.model_dump()))
    finally:
        await engine.dispose()
    print("Datos ficticios de AgeCare QA disponibles.", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check-config", action="store_true")
    modes.add_argument("--start", action="store_true", help="Migrate, seed and serve.")
    args = parser.parse_args()
    check_config()
    if args.check_config:
        return

    original_directory = Path.cwd()
    with TemporaryDirectory(prefix="agecare-localqa-") as directory:
        os.chdir(directory)
        try:
            configure_qa()
            if args.start:
                from alembic import command
                from alembic.config import Config

                config = Config(str(BACKEND / "alembic.ini"))
                config.set_main_option("script_location", str(BACKEND / "alembic"))
                command.upgrade(config, "head")

            asyncio.run(seed())
            if args.start:
                import uvicorn

                uvicorn.run("app.main:app", host="0.0.0.0", port=8000)
        finally:
            os.chdir(original_directory)


if __name__ == "__main__":
    main()
