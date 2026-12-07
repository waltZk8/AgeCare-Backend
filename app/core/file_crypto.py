"""
Cifrado propio de fotos y archivos guardados en la base (AES-256-GCM).

Con FILE_ENCRYPTION_KEY configurada, todo archivo nuevo se guarda cifrado.
Los guardados antes se siguen leyendo tal cual y se cifran con
`python -m scripts.cifrar_archivos`. Si la clave se pierde, los archivos
cifrados no se pueden recuperar.
"""
import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import LargeBinary, Text
from sqlalchemy.types import TypeDecorator

from app.core.config import get_settings

MAGIC = b"AGCENC1\x00"
_NONCE_SIZE = 12


def parse_key(value: str) -> bytes:
    try:
        key = base64.b64decode(value, altchars=b"-_", validate=True)
    except ValueError:
        key = b""
    if len(key) != 32:
        raise ValueError("FILE_ENCRYPTION_KEY debe ser de 32 bytes en base64.")
    return key


def _cipher() -> AESGCM | None:
    value = get_settings().file_encryption_key.get_secret_value()
    return AESGCM(parse_key(value)) if value else None


def encrypt(data: bytes) -> bytes:
    cipher = _cipher()
    if cipher is None:
        return data
    nonce = os.urandom(_NONCE_SIZE)
    return MAGIC + nonce + cipher.encrypt(nonce, data, MAGIC)


def decrypt(data: bytes) -> bytes:
    if not data.startswith(MAGIC):
        return data
    cipher = _cipher()
    if cipher is None:
        raise RuntimeError("Hay archivos cifrados y falta FILE_ENCRYPTION_KEY.")
    body = data[len(MAGIC):]
    return cipher.decrypt(body[:_NONCE_SIZE], body[_NONCE_SIZE:], MAGIC)


TEXT_MAGIC = "\x01agc1:"


def encrypt_text(value: str) -> str:
    # El carácter de control marca lo cifrado: no se acepta al inicio de un texto.
    value = value.lstrip("\x01")
    if _cipher() is None:
        return value
    return TEXT_MAGIC + base64.b64encode(encrypt(value.encode())).decode()


def decrypt_text(value: str) -> str:
    if not value.startswith(TEXT_MAGIC):
        return value
    return decrypt(base64.b64decode(value[len(TEXT_MAGIC):])).decode()


class EncryptedText(TypeDecorator):
    """Columna TEXT que cifra al guardar y descifra al leer.

    La base no puede buscar, ordenar ni comparar por su contenido.
    """

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else encrypt_text(value)

    def process_result_value(self, value, dialect):
        return None if value is None else decrypt_text(value)


class EncryptedBytes(TypeDecorator):
    """Columna BYTEA que cifra al guardar y descifra al leer."""

    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else encrypt(bytes(value))

    def process_result_value(self, value, dialect):
        return None if value is None else decrypt(bytes(value))
