"""
Importa todos los modelos ORM en un solo lugar.

Esto cumple dos propósitos:
  1. Registra las tres clases mapeadas contra `Base.metadata` para que
     `alembic/env.py` (que importa `app.models`) vea el esquema completo al
     autogenerar migraciones.
  2. Resuelve los forward-references en string (ej. `Mapped["PatientMember"]`
     dentro de user.py) que usan las relaciones bidireccionales, ya que
     SQLAlchemy solo puede resolverlos si ambas clases fueron importadas
     antes de que se configuren los mappers.

Cualquier modelo nuevo (vitals, medications, alerts, etc. en próximos
sprints) debe agregar aquí su import.
"""
from app.models.patient import Patient  # noqa: F401
from app.models.patient_member import PatientMember  # noqa: F401
from app.models.password_reset import PasswordResetCode  # noqa: F401
from app.models.user import User  # noqa: F401
from app.models.circle import CircleInvitation, CircleMessage, CircleAttachment, EmailConfirmation  # noqa: F401
from app.models.shared_care import CareControl, CirclePhoto, PhotoStorageLock  # noqa: F401
from app.models.marketplace import CaregiverListing, CareInquiry, InquiryMessage  # noqa: F401
from app.models.caregiver_review import CaregiverReview  # noqa: F401
from app.models.photo_reaction import PhotoReaction  # noqa: F401
from app.models.premium import PremiumProfile, CareJobOffer  # noqa: F401
from app.models.routine import RoutineActivity  # noqa: F401
from app.models.product import RefreshSession, ProfessionalAsset, NoticeRead, PushSubscription  # noqa: F401
from app.models.mobile_notices import DeviceToken, HelpAlert, ReminderSyncCredential  # noqa: F401

__all__ = ["User", "Patient", "PatientMember"]

from app.models.medication import Medication, ScheduledDose  # noqa: F401
from app.models.dose_alert import DoseAlert  # noqa: F401
from app.models.care_note import CareNote  # noqa: F401

from app.models.vital import VitalReading  # noqa: F401
from app.models.vital_threshold import VitalThreshold  # noqa: F401

from app.models.content_report import ContentReport  # noqa: F401
from app.models.elder_pairing import ElderDevicePairing, ElderPairing  # noqa: F401
from app.models.console_feed import ConsoleFeedCursor, ConsoleFeedItem  # noqa: F401
from app.models.subscription import Subscription  # noqa: F401
from app.models.moderation import ModerationRemoval  # noqa: F401
from app.models.assistant import AssistantConversation, AssistantMessage  # noqa: F401
