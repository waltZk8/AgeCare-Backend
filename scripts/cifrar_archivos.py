"""
Cifra lo guardado antes de configurar FILE_ENCRYPTION_KEY: fotos, archivos,
mensajes y datos médicos.

    python -m scripts.cifrar_archivos            # solo cuenta, no cambia nada
    python -m scripts.cifrar_archivos --aplicar  # cifra

Aplicar la migración antes y hacer un respaldo de la base. Se puede repetir.
"""
import asyncio
import sys

from sqlalchemy import LargeBinary, Text, column, select, table, update
from sqlalchemy.dialects.postgresql import ARRAY

from app.core.config import get_settings
from app.core.database import AsyncSessionLocal
from app.core.file_crypto import MAGIC, TEXT_MAGIC, decrypt, decrypt_text, encrypt, encrypt_text
from app.models.assistant import AssistantConversation, AssistantMessage
from app.models.care_note import CareNote
from app.models.circle import CircleAttachment, CircleMessage
from app.models.marketplace import InquiryMessage
from app.models.medication import Medication, ScheduledDose
from app.models.patient import Patient
from app.models.product import ProfessionalAsset
from app.models.routine import RoutineActivity
from app.models.shared_care import CareControl, CirclePhoto, ControlAttachment

# (tipo guardado, tipo sin cifrador, ya está cifrado, cifrar, descifrar)
BYTES = (LargeBinary, lambda v: bytes(v).startswith(MAGIC), lambda v: encrypt(bytes(v)), decrypt)
TEXT = (Text, lambda v: v.startswith(TEXT_MAGIC), encrypt_text, decrypt_text)
LIST = (ARRAY(Text), lambda v: all(i.startswith(TEXT_MAGIC) for i in v),
        lambda v: [i if i.startswith(TEXT_MAGIC) else encrypt_text(i) for i in v],
        lambda v: [decrypt_text(i) for i in v])

COLUMNS = (
    (CirclePhoto, "image", BYTES),
    (ControlAttachment, "content", BYTES),
    (CircleAttachment, "content", BYTES),
    (ProfessionalAsset, "content", BYTES),
    (CircleMessage, "text", TEXT),
    (InquiryMessage, "text", TEXT),
    (CareNote, "body", TEXT),
    (CareControl, "notes", TEXT),
    (Patient, "notes", TEXT),
    (Patient, "conditions", LIST),
    (RoutineActivity, "notes", TEXT),
    (Medication, "name", TEXT),
    (Medication, "dose", TEXT),
    (Medication, "instructions", TEXT),
    (ScheduledDose, "name", TEXT),
    (ScheduledDose, "dose", TEXT),
    (ScheduledDose, "instructions", TEXT),
    (ScheduledDose, "reason", TEXT),
    (AssistantConversation, "title", TEXT),
    (AssistantMessage, "text", TEXT),
    (AssistantMessage, "detail", TEXT),
)


async def run(session, apply: bool) -> dict[str, int]:
    pending = {}
    for model, name, (kind, sealed, seal, opened) in COLUMNS:
        keys = [key.name for key in model.__table__.primary_key]
        # Tabla sin el tipo cifrador: se lee y escribe lo guardado tal como está.
        raw = table(model.__tablename__, *(column(key, model.__table__.c[key].type) for key in keys),
                    column(name, kind))
        ids = (await session.execute(select(*(raw.c[key] for key in keys)))).all()
        count = 0
        for row in ids:
            where = [raw.c[key] == value for key, value in zip(keys, row)]
            data = await session.scalar(select(raw.c[name]).where(*where))
            if not data or sealed(data):
                continue
            count += 1
            if apply:
                value = seal(data)
                original = bytes(data) if kind is LargeBinary else data
                if opened(value) != original:
                    raise RuntimeError("La verificación del cifrado falló.")
                # La condición sobre el valor leído evita pisar un cambio simultáneo.
                await session.execute(update(raw).where(*where, raw.c[name] == data).values({name: value}))
                await session.commit()
        pending[f"{model.__tablename__}.{name}"] = count
    return pending


async def main(apply: bool) -> None:
    if apply and not get_settings().file_encryption_key.get_secret_value():
        raise SystemExit("Falta FILE_ENCRYPTION_KEY: no se cambia nada.")
    async with AsyncSessionLocal() as session:
        for name, count in (await run(session, apply)).items():
            print(f"{name}: {count} {'cifrados' if apply else 'sin cifrar'}")


if __name__ == "__main__":
    asyncio.run(main("--aplicar" in sys.argv[1:]))
