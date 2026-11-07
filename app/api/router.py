"""
Router raíz de la API v1.

Cuelga cada feature (auth, patients, ...) bajo el mismo prefijo, tal como
describe la sección 2.1 de la Especificación de Endpoints Backend v1:
todas las rutas REST viven bajo /api/v1. A medida que se implementen nuevos
módulos (health/vitals, medications, alerts, ...) su router se agrega aquí,
uno por línea, manteniendo la correspondencia 1:1 con `lib/features/` del
frontend.
"""
from fastapi import APIRouter

from app.features.auth.router import router as auth_router
from app.features.patients.router import router as patients_router

api_v1_router = APIRouter()

api_v1_router.include_router(auth_router)
api_v1_router.include_router(patients_router)

from app.features.account_router import router as account_router
api_v1_router.include_router(account_router)

from app.features.assistant_router import router as assistant_router
api_v1_router.include_router(assistant_router)
from app.features.circle_router import router as circle_router
from app.features.email_confirmation import router as email_router
api_v1_router.include_router(circle_router)
api_v1_router.include_router(email_router)
from app.features.shared_care import router as shared_care_router
api_v1_router.include_router(shared_care_router)
from app.features.marketplace import router as marketplace_router
api_v1_router.include_router(marketplace_router)
from app.features.routine import router as routine_router
api_v1_router.include_router(routine_router)
from app.features.professional_assets import router as professional_assets_router
api_v1_router.include_router(professional_assets_router)
from app.features.notifications import router as notifications_router
from app.features.push import router as push_router
api_v1_router.include_router(notifications_router)
api_v1_router.include_router(push_router)

from app.features.chat_attachments import router as chat_attachments_router
api_v1_router.include_router(chat_attachments_router)

from app.features.medications import router as medication_router
api_v1_router.include_router(medication_router)

from app.features.vitals import router as vitals_router
api_v1_router.include_router(vitals_router)
from app.features.auth.password_recovery import router as recovery_router
api_v1_router.include_router(recovery_router)
from app.features.circle_overview import router as overview_router
api_v1_router.include_router(overview_router)
