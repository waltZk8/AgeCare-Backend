import base64
import unittest
from uuid import uuid4
from unittest.mock import patch

from pydantic import SecretStr
from sqlalchemy import LargeBinary, column, select, table, text as sql
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core import file_crypto
from app.core.config import get_settings
from app.models.circle import CircleMessage
from app.models.enums import RoleType
from app.models.patient import Patient
from app.models.product import ProfessionalAsset
from scripts.cifrar_archivos import BYTES, run

KEY = base64.urlsafe_b64encode(b"k" * 32).decode()


def with_key(value):
    return patch.object(get_settings(), "file_encryption_key", SecretStr(value))


class CryptoTests(unittest.TestCase):
    def test_round_trip_and_legacy(self):
        with with_key(KEY):
            sealed = file_crypto.encrypt(b"examen")
            self.assertNotIn(b"examen", sealed)
            self.assertEqual(file_crypto.decrypt(sealed), b"examen")
            self.assertEqual(file_crypto.decrypt(b"antiguo"), b"antiguo")
        with with_key(""):
            self.assertEqual(file_crypto.encrypt(b"examen"), b"examen")
            with self.assertRaises(RuntimeError):
                file_crypto.decrypt(sealed)

    def test_tampering_is_rejected(self):
        with with_key(KEY):
            sealed = bytearray(file_crypto.encrypt(b"examen"))
            sealed[-1] ^= 1
            with self.assertRaises(Exception):
                file_crypto.decrypt(bytes(sealed))

    def test_invalid_key(self):
        with self.assertRaises(ValueError):
            file_crypto.parse_key("corta")


class BackfillTests(unittest.IsolatedAsyncioTestCase):
    async def test_encrypts_old_rows_once(self):
        engine = create_async_engine("sqlite+aiosqlite://")
        async with engine.begin() as connection:
            await connection.exec_driver_sql(
                "CREATE TABLE professional_assets (user_id CHAR(32), kind TEXT, content BLOB)")
            await connection.exec_driver_sql(
                "INSERT INTO professional_assets VALUES ('" + "1" * 32 + "', 'photo', x'686f6c61')")
        raw = table("professional_assets", column("content", LargeBinary))
        sessions = async_sessionmaker(engine)
        with with_key(KEY), patch("scripts.cifrar_archivos.COLUMNS", ((ProfessionalAsset, "content", BYTES),)):
            async with sessions() as session:
                self.assertEqual(await run(session, False), {"professional_assets.content": 1})
                await run(session, True)
                self.assertEqual(await run(session, False), {"professional_assets.content": 0})
                stored = await session.scalar(select(raw.c.content))
                self.assertTrue(bytes(stored).startswith(file_crypto.MAGIC))
                self.assertEqual(file_crypto.decrypt(bytes(stored)), b"hola")
        await engine.dispose()


class TextEncryptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_messages_are_sealed_and_mood_survives(self):
        engine = create_async_engine("sqlite+aiosqlite://")
        async with engine.begin() as connection:
            await connection.exec_driver_sql(
                "CREATE TABLE circle_messages (id CHAR(32) PRIMARY KEY, patient_id CHAR(32), author_id CHAR(32),"
                " author_role TEXT, text TEXT, is_assistant BOOLEAN, mood TEXT, client_id CHAR(32), request_hash TEXT,"
                " created_at DATETIME DEFAULT CURRENT_TIMESTAMP)")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        with with_key(KEY):
            async with sessions() as session:
                session.add(CircleMessage(patient_id=uuid4(), author_id=uuid4(), author_role=RoleType.ELDER,
                                          text="Hoy me siento mal. Me duele", client_id=uuid4()))
                await session.commit()
                stored = (await session.execute(sql("SELECT text, mood FROM circle_messages"))).one()
                self.assertTrue(stored.text.startswith(file_crypto.TEXT_MAGIC))
                self.assertNotIn("duele", stored.text)
                self.assertEqual(stored.mood, "mal")
                self.assertEqual(await session.scalar(select(CircleMessage.text)), "Hoy me siento mal. Me duele")
        await engine.dispose()

    def test_old_text_is_still_readable(self):
        with with_key(KEY):
            self.assertEqual(file_crypto.decrypt_text("antiguo"), "antiguo")

    def test_conditions_are_sealed_item_by_item(self):
        dialect = postgresql.asyncpg.dialect()
        column_type = Patient.__table__.c.conditions.type
        with with_key(KEY):
            bound = column_type.dialect_impl(dialect).bind_processor(dialect)(["Artrosis"])
            self.assertTrue(bound[0].startswith(file_crypto.TEXT_MAGIC))
            self.assertEqual([file_crypto.decrypt_text(item) for item in bound], ["Artrosis"])