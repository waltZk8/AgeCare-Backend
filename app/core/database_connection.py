"""Opciones comunes para la API y las migraciones PostgreSQL."""
import ssl

from sqlalchemy.engine import make_url


def connection_options(database_url: str, use_ssl: bool):
    url = make_url(database_url)
    if url.get_backend_name() != "postgresql":
        raise ValueError("DATABASE_URL debe ser una URL de PostgreSQL")
    url = url.set(drivername="postgresql+asyncpg")
    url = url.difference_update_query(["sslmode", "channel_binding"])
    connect_args = {"ssl": ssl.create_default_context()} if use_ssl else {}
    return url, connect_args
