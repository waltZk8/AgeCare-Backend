"""Entrega por correo del código de invitación para la app móvil."""
import html
import logging
import httpx
from app.core.config import get_settings

logger = logging.getLogger('agecare.invitation')


async def send_invitation(email: str, patient_name: str, role: str, token: str) -> str:
    settings = get_settings()
    if not settings.email_enabled or not settings.brevo_api_key.get_secret_value() or not settings.email_from:
        return 'not_configured'
    roles = {'family':'Familia', 'caregiver':'Cuidador', 'doctor':'Médico', 'elder':'Adulto mayor'}
    label = roles.get(role, 'Integrante')
    display = ' '.join(token[index:index + 4] for index in range(0, 12, 4)) if token.isdecimal() and len(token) == 12 else token
    body = f'<h1>Invitación a AgeCare</h1><p>Te invitan al círculo de {html.escape(patient_name)} como {html.escape(label)}.</p><p>Abre AgeCare en tu teléfono, entra con este correo y pega el siguiente código en Aceptar invitación:</p><p style="overflow-wrap:anywhere;font-family:monospace">{html.escape(display)}</p><p>Vence en siete días y se usa una sola vez. Si no reconoces esta invitación, ignórala.</p>'
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
            response = await client.post('https://api.brevo.com/v3/smtp/email', headers={'api-key':settings.brevo_api_key.get_secret_value()}, json={
                'sender':{'name':'AgeCare', 'email':str(settings.email_from)}, 'to':[{'email':email}],
                'subject':'Invitación a un círculo de AgeCare', 'htmlContent':body,
                'textContent':f'Te invitan al círculo de {patient_name} como {label}. Abre AgeCare en tu teléfono, entra con este correo y pega el código en Aceptar invitación: {display}\nVence en siete días; confirma tu cuenta antes de aceptarla.'})
        if response.status_code == 201:
            return 'sent'
        logger.warning('invitation_delivery_rejected status=%s', response.status_code)
    except httpx.HTTPError:
        logger.warning('invitation_delivery_transport_error')
    return 'failed'
