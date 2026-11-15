"""Entrega de invitación; el enlace usa fragmento, no parámetros de consulta."""
import html
import logging
import httpx
from app.core.config import get_settings

logger = logging.getLogger('agecare.invitation')


async def send_invitation(email: str, patient_name: str, role: str, token: str, legacy_url: str) -> str:
    settings = get_settings()
    if not settings.email_enabled or not settings.brevo_api_key.get_secret_value() or not settings.email_from:
        return 'not_configured'
    roles = {'family':'Familia', 'caregiver':'Cuidador', 'doctor':'Médico', 'elder':'Adulto mayor'}
    label = roles.get(role, 'Integrante')
    display = ' '.join(token[index:index + 4] for index in range(0, 12, 4)) if token.isdecimal() and len(token) == 12 else token
    web_fallback = '' if token.isdecimal() and len(token) == 12 else f'<p>Si todavía usas la versión web, <a href="{html.escape(legacy_url, quote=True)}">revisa la invitación aquí</a>.</p>'
    text_fallback = '' if token.isdecimal() and len(token) == 12 else f'\nSi todavía usas la versión web: {legacy_url}'
    body = f'<h1>Invitación a AgeCare</h1><p>Te invitan al círculo de {html.escape(patient_name)} como {html.escape(label)}.</p><p>Abre AgeCare en tu teléfono, entra con este correo y pega el siguiente código en Aceptar invitación:</p><p style="overflow-wrap:anywhere;font-family:monospace">{html.escape(display)}</p>{web_fallback}<p>Vence en siete días y se usa una sola vez. Si no reconoces esta invitación, ignórala.</p>'
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
            response = await client.post('https://api.brevo.com/v3/smtp/email', headers={'api-key':settings.brevo_api_key.get_secret_value()}, json={
                'sender':{'name':'AgeCare', 'email':str(settings.email_from)}, 'to':[{'email':email}],
                'subject':'Invitación a un círculo de AgeCare', 'htmlContent':body,
                'textContent':f'Te invitan al círculo de {patient_name} como {label}. Abre AgeCare en tu teléfono, entra con este correo y pega el código en Aceptar invitación: {display}{text_fallback}\nVence en siete días; confirma tu cuenta antes de aceptarla.'})
        if response.status_code == 201:
            return 'sent'
        logger.warning('invitation_delivery_rejected status=%s', response.status_code)
    except httpx.HTTPError:
        logger.warning('invitation_delivery_transport_error')
    return 'failed'
