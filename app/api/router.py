"""
Router raíz de la API v1.

Cuelga cada feature (auth, patients, ...) bajo el mismo prefijo, tal como
describe la sección 2.1 de la Especificación de Endpoints Backend v1:
todas las rutas REST viven bajo /api/v1. A medida que se implementen nuevos
módulos (health/vitals, medications, alerts, ...) su router se agrega aquí,
uno por línea, manteniendo la correspondencia 1:1 con `lib/features/` del
frontend.
"""
from fastapi import APIRouter, Depends

from app.features.auth.router import require_standard_email_account, router as auth_router
from app.features.patients.router import router as patients_router

api_v1_router = APIRouter()

api_v1_router.include_router(auth_router)
api_v1_router.include_router(patients_router)

from app.features.account_router import router as account_router
api_v1_router.include_router(account_router)

from app.features.assistant_router import router as assistant_router
api_v1_router.include_router(assistant_router)
from app.features.circle_router import router as circle_router
from app.features.elder_pairing import router as elder_pairing_router
from app.features.email_confirmation import resend, router as email_router, verify_mobile_code
api_v1_router.include_router(circle_router)
api_v1_router.include_router(elder_pairing_router)

# Keep the existing handlers and protect only the authenticated email flows.
authenticated_email = APIRouter()
public_email = APIRouter()
for route in email_router.routes:
    if route.endpoint in (resend, verify_mobile_code):
        authenticated_email.routes.append(route)
    else:
        public_email.routes.append(route)
api_v1_router.include_router(authenticated_email, dependencies=[Depends(require_standard_email_account)])
api_v1_router.include_router(public_email)
from app.features.shared_care import router as shared_care_router
api_v1_router.include_router(shared_care_router)
from app.features.marketplace import router as marketplace_router
api_v1_router.include_router(marketplace_router)
from app.features.routine import router as routine_router, reminders_router
api_v1_router.include_router(routine_router)
api_v1_router.include_router(reminders_router)
from app.features.circle_overview import router as circle_overview_router
api_v1_router.include_router(circle_overview_router)
from app.features.professional_assets import router as professional_assets_router
api_v1_router.include_router(professional_assets_router)
from app.features.notifications import router as notifications_router
from app.features.push import router as push_router
api_v1_router.include_router(notifications_router)
api_v1_router.include_router(push_router)
from app.features.reminder_sync import router as reminder_sync_router
api_v1_router.include_router(reminder_sync_router)
from app.features.help_alerts import router as help_alerts_router, response_router as help_response_router
api_v1_router.include_router(help_alerts_router)
api_v1_router.include_router(help_response_router)

from app.features.chat_attachments import router as chat_attachments_router
api_v1_router.include_router(chat_attachments_router)

from app.features.medications import router as medication_router
api_v1_router.include_router(medication_router)

from app.features.vitals import router as vitals_router
api_v1_router.include_router(vitals_router)

from app.features.usage import router as usage_router
api_v1_router.include_router(usage_router)

from app.features.support import router as support_router
api_v1_router.include_router(support_router)

from app.features.admin_notifications import router as admin_notifications_router
api_v1_router.include_router(admin_notifications_router)

from app.features.terms import router as terms_router
api_v1_router.include_router(terms_router)

from app.features.news import router as news_router
api_v1_router.include_router(news_router)

from app.features.spike_integration import router as wearable_router
api_v1_router.include_router(wearable_router)

from app.features.moderation import router as moderation_router
api_v1_router.include_router(moderation_router)

from app.features.console_feed import router as console_feed_router
api_v1_router.include_router(console_feed_router)

from app.features.clinical_files import router as clinical_files_router
api_v1_router.include_router(clinical_files_router)

from app.features.dose_alerts import router as dose_alerts_router
api_v1_router.include_router(dose_alerts_router)

from app.features.care_notes import router as care_notes_router
api_v1_router.include_router(care_notes_router)

from app.features.clinical_alerts import router as clinical_alerts_router
api_v1_router.include_router(clinical_alerts_router)

from app.features.wellbeing import router as wellbeing_router
api_v1_router.include_router(wellbeing_router)

from app.features.caregiver_reviews import router as caregiver_reviews_router
api_v1_router.include_router(caregiver_reviews_router)
from app.features.caregiver_plan import router as caregiver_plan_router
api_v1_router.include_router(caregiver_plan_router)
