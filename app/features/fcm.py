"""FCM HTTP v1. El texto visible se proyecta en el servidor por tipo de aviso."""
import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from functools import lru_cache

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from sqlalchemy import delete, select
from sqlalchemy.orm import undefer

from app.core.config import get_settings
from app.models.mobile_notices import DeviceToken
from app.models.product import RefreshSession

logger = logging.getLogger("agecare.fcm")
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
HELP_CHANNEL = "agecare_help_v1"
UPDATES_CHANNEL = "agecare_updates_v1"
AGENDA_CHANGED = "agenda_changed"
HELP_RING = "help_ring"
BODIES = {
    "help": "Pidieron ayuda en tu círculo. Abre AgeCare para consultar.",
    "activity_done": "Se marcó una actividad como realizada. Abre AgeCare para consultar.",
    "update": "Tienes novedades. Abre AgeCare para consultar.",
    "chat": "Recibiste un mensaje en el chat de tu círculo.",
    "memory": "Subieron una foto a Recuerdos.",
    "clinical_photo": "Subieron una foto clínica.",
    "document": "Agregaron un documento de salud.",
    "control": "Actualizaron un registro de la bitácora.",
    "routine": "Actualizaron una actividad de tu rutina.",
    "dose": "Hay una toma de medicamento por revisar.",
    "vital": "Hay una alerta de signo vital.",
    "fall": "Hay un aviso de caída.",
    "inquiry": "Hay una novedad en tus consultas del Marketplace.",
}


class FcmSender:
    def __init__(self, project_id, client_email, private_key, transport=None):
        self.project_id = project_id
        self.client_email = client_email
        self.private_key = private_key
        self.transport = transport
        self._token = ""
        self._expires = 0.0
        self._lock = asyncio.Lock()
        self._requests = asyncio.Semaphore(8)

    async def _access(self, client, rejected=""):
        async with self._lock:
            now = time.time()
            if self._token and rejected != self._token and now < self._expires:
                return self._token
            assertion = jwt.encode({
                "iss": self.client_email,
                "scope": SCOPE,
                "aud": TOKEN_URL,
                "iat": int(now),
                "exp": int(now) + 3600,
            }, self.private_key, algorithm="RS256")
            response = await client.post(TOKEN_URL, data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            })
            response.raise_for_status()
            value = response.json()
            token = value["access_token"]
            expires = int(value["expires_in"])
            if not isinstance(token, str) or not token or expires < 1:
                raise ValueError("Invalid OAuth response")
            self._token = token
            self._expires = now + max(1, min(expires, 3600) - 60)
            return self._token

    async def send(self, client, token, category, extra=None):
        data = dict(extra or {})
        title = data.pop("title", None)
        body = data.pop("body", None)
        personalized = bool(title and body)
        message = {
            "token": token,
            "data": {"category": category, **data},
        }
        if category == AGENDA_CHANGED:
            message["android"] = {"priority": "HIGH", "ttl": "600s", "collapse_key": AGENDA_CHANGED}
        elif category == HELP_RING:
            message["android"] = {"priority": "HIGH", "ttl": "60s"}
        else:
            message["notification"] = {
                "title": title if personalized else "AgeCare",
                "body": body if personalized else BODIES[category],
            }
            if category == 'help' and (extra or {}).get('simulation') == 'true':
                message['notification']['body'] = 'SIMULACIÓN de pedido de ayuda en tu círculo. Abre AgeCare.'
            message["android"] = {
                "priority": "HIGH",
                "ttl": "900s" if personalized and category != "help" else "3600s",
                "notification": {
                    "channel_id": HELP_CHANNEL if category == "help" else UPDATES_CHANNEL,
                    "visibility": "PRIVATE",
                    **({"tag": data["group"]} if data.get("group") else {}),
                },
            }
        payload = {"message": message}
        url = f"https://fcm.googleapis.com/v1/projects/{self.project_id}/messages:send"
        async with self._requests:
            access = await self._access(client)
            response = await client.post(url, headers={"Authorization": f"Bearer {access}"}, json=payload)
            if response.status_code == 401:
                access = await self._access(client, rejected=access)
                response = await client.post(url, headers={"Authorization": f"Bearer {access}"}, json=payload)
        if response.is_success:
            return "accepted"
        try:
            details = response.json()["error"]["details"]
            if any(
                d.get("@type") == "type.googleapis.com/google.firebase.fcm.v1.FcmError"
                and d.get("errorCode") == "UNREGISTERED" for d in details
            ):
                return "unregistered"
        except (ValueError, TypeError, KeyError, AttributeError):
            pass
        logger.warning("fcm_delivery_rejected status=%s", response.status_code)
        return "failed"


@lru_cache(maxsize=1)
def get_sender():
    raw = get_settings().fcm_service_account_json.get_secret_value()
    if not raw.strip():
        return None
    try:
        if len(raw) > 32768:
            raise ValueError()
        account = json.loads(raw)
        project = account["project_id"]
        email = account["client_email"]
        if not re.fullmatch(r"[a-z][a-z0-9-]{4,29}", project):
            raise ValueError()
        if not re.fullmatch(r"[^@\s]{1,100}@[^@\s]{1,150}", email):
            raise ValueError()
        key = load_pem_private_key(account["private_key"].encode(), password=None)
        if not isinstance(key, RSAPrivateKey) or key.key_size < 2048:
            raise ValueError()
        return FcmSender(project, email, key)
    except Exception:
        logger.warning("fcm_configuration_invalid")
        return None


def active_sessions(now):
    return (
        RefreshSession.revoked_at.is_(None),
        RefreshSession.used_at.is_(None),
        RefreshSession.expires_at > now,
    )


async def deliver_mobile(db, users, category, *, timeout=7.0, payload_for=None):
    sender = get_sender()
    if sender is None or not users:
        return 0
    now = datetime.now(timezone.utc)
    rows = []
    outcomes = []

    async def deliver_one(client, row):
        try:
            if payload_for is None:
                result = await sender.send(client, row.token, category)
            else:
                result = await sender.send(client, row.token, category, payload_for(row))
            outcomes.append((row, result))
        except Exception:
            logger.warning("fcm_transport_unavailable")

    try:
        async with asyncio.timeout(timeout):
            active = select(RefreshSession.id).where(
                RefreshSession.user_id == DeviceToken.user_id,
                RefreshSession.family_id == DeviceToken.family_id,
                *active_sessions(now),
            ).exists()
            devices = select(DeviceToken).options(undefer(DeviceToken.token)).where(DeviceToken.user_id.in_(users), active)
            if category == AGENDA_CHANGED:
                devices = devices.where(DeviceToken.agenda_sync.is_(True))
            if category == HELP_RING:
                devices = devices.where(DeviceToken.help_ring.is_(True))
            rows = list(await db.scalars(devices))
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(3, connect=2), follow_redirects=False,
                trust_env=False, transport=sender.transport,
            ) as client:
                await asyncio.gather(*(deliver_one(client, row) for row in rows))
    except TimeoutError:
        logger.warning("fcm_delivery_timeout")
    for row, result in outcomes:
        if result == "unregistered":
            await db.execute(delete(DeviceToken).where(
                DeviceToken.id == row.id,
                DeviceToken.family_id == row.family_id,
                DeviceToken.user_id == row.user_id,
                DeviceToken.updated_at == row.updated_at,
            ))
    return sum(result == "accepted" for _, result in outcomes)
