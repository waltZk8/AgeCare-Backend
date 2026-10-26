"""Entrega de invitación; el enlace usa fragmento, no parámetros de consulta."""
import html
import logging
import httpx
from app.core.config import get_settings

logger = logging.getLogger('agecare.invitation')


async def send_invitation(email: str, patient_name: str, role: str, url: str) -> str:
    settings = get_settings()
    if not settings.email_enabled or not settings.brevo_api_key.get_secret_value() or not settings.email_from:
        return 'not_configured'
    roles = {'family':'Familia', 'caregiver':'Cuidador', 'doctor':'Médico', 'elder':'Adulto mayor'}
    label = roles.get(role, 'Integrante')
    body = f'<h1>Invitación a AgeCare</h1><p>Te invitan al círculo de {html.escape(patient_name)} como {html.escape(label)}.</p><p><a href="{html.escape(url, quote=True)}">Revisar y aceptar invitación</a></p><p>Entra con este correo y confirma tu cuenta. Vence en siete días y se usa una sola vez. Si no reconoces esta invitación, ignórala.</p>'
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
            response = await client.post('https://api.brevo.com/v3/smtp/email', headers={'api-key':settings.brevo_api_key.get_secret_value()}, json={
                'sender':{'name':'AgeCare', 'email':str(settings.email_from)}, 'to':[{'email':email}],
                'subject':'Invitación a un círculo de AgeCare', 'htmlContent':body,
                'textContent':f'Te invitan al círculo de {patient_name} como {label}. Revisa la invitación: {url}\nVence en siete días; entra con este correo y confirma tu cuenta.'})
        if response.status_code == 201:
            return 'sent'
        logger.warning('invitation_delivery_rejected status=%s', response.status_code)
    except httpx.HTTPError:
        logger.warning('invitation_delivery_transport_error')
    return 'failed'
