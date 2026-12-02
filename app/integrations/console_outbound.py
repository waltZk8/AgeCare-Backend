"""Ajusta lo que se envía a los límites de la consola y guarda lo que responde."""
import hashlib
import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select, text, update

from app.core import database
from app.integrations import console_client
from app.integrations.console_client import configured, console
from app.models.enums import RoleType
from app.models.marketplace import CaregiverListing
from app.models.product import ProfessionalAsset
from app.models.user import User

log = logging.getLogger(__name__)


def ticket_subject(subject):
    # La consola exige al menos 5 caracteres.
    return subject if len(subject) >= 5 else f"Ticket: {subject}"


def contact_email(user):
    # Las cuentas asistidas no tienen correo y la consola rechaza el dominio interno.
    if user.email.endswith(".invalid"):
        return f"sin-correo.{user.id}@agecare.example.com"
    return user.email


async def forward_ticket(ticket_id, payload):
    result = await console.create_ticket(payload)
    number = result.get("number") if result else None
    if type(number) is not int or number <= 0:
        return
    try:
        async with database.AsyncSessionLocal() as db:
            await db.execute(text(
                "UPDATE support_tickets SET ticket_number=:number WHERE id=:id AND ticket_number IS NULL"
            ), {"number": number, "id": ticket_id})
            await db.commit()
    except Exception:
        log.warning("Console ticket number could not be stored")


def _specialties(services):
    parts = (part.strip() for part in services.replace(";", ",").replace("\n", ",").split(","))
    return [part for part in parts if part][:20]


async def _profile(db, user_id):
    """Perfil publicado listo para enviar, o None si no corresponde enviarlo."""
    row = await db.get(CaregiverListing, user_id)
    user = await db.get(User, user_id)
    if (row is None or not row.published or user is None or not user.email_verified
            or user.profile_role != RoleType.CAREGIVER):
        return None
    certificate = await db.scalar(select(ProfessionalAsset.user_id).where(
        ProfessionalAsset.user_id == user_id, ProfessionalAsset.kind == "certificate",
        ProfessionalAsset.share_with_families.is_(True)))
    payload = dict(
        display_name=row.display_name, email=contact_email(user), zone=row.commune,
        specialties=_specialties(row.services), languages=[],
        # Sin verificación de certificados. Las estadísticas de reseñas de K
        # son locales a la vitrina; este puente conserva sus campos legado.
        certifications_count=int(certificate is not None), certifications_verified_count=0,
        rating_avg=None, reviews_count=0)
    # Incluye el destino: al cambiar de consola, los perfiles vuelven a enviarse.
    signature = json.dumps([console_client.get_settings().console_base_url, payload], sort_keys=True)
    digest = hashlib.sha256(signature.encode()).hexdigest()
    return payload, digest, row.console_digest


async def send_caregiver(user_id):
    if not configured():
        return
    try:
        async with database.AsyncSessionLocal() as db:
            found = await _profile(db, user_id)
        if found is None or found[1] == found[2]:
            return
        payload, digest, _ = found
        result = await console.put_caregiver(
            user_id, {**payload, "submitted_at": datetime.now(timezone.utc).isoformat()})
        if not result or "error" in result:
            return
        async with database.AsyncSessionLocal() as db:
            await db.execute(update(CaregiverListing).where(CaregiverListing.user_id == user_id)
                             .values(console_digest=digest))
            await db.commit()
    except Exception:
        log.warning("Console caregiver delivery failed")


async def send_pending_caregivers():
    """Reintenta y recupera los perfiles publicados antes de activar la integración."""
    if not configured():
        return
    async with database.AsyncSessionLocal() as db:
        ids = list(await db.scalars(select(CaregiverListing.user_id).where(
            CaregiverListing.published.is_(True)).order_by(CaregiverListing.user_id).limit(500)))
    for user_id in ids:
        await send_caregiver(user_id)
