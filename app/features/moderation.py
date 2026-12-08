"""Authenticated, local capture of reports about visible content."""
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.capabilities import ROLE_CAPABILITIES
from app.core.exceptions import AppError, not_found
from app.core.rate_limit import check_rate_limit
from app.features.moderation_removals import visible
from app.integrations import console_client, console_delivery
from app.models.circle import CircleMessage
from app.models.content_report import ContentReport
from app.models.enums import RoleType
from app.models.marketplace import CaregiverListing
from app.models.patient import Patient
from app.models.patient_member import PatientMember
from app.models.shared_care import CirclePhoto
from app.models.user import User

router = APIRouter(prefix="/moderation", tags=["moderation"])


class ReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    content_type: Literal["caregiver_profile", "message", "chat_message", "review", "photo", "news"]
    is_safety_report: bool = False
    content_ref: UUID
    reason: str = Field(min_length=1, max_length=500)


async def visible_target(db: AsyncSession, user: User, report: ReportInput, export: bool):
    kind = report.content_type
    if kind == "review":
        from app.features.caregiver_reviews import accessible_listing
        from app.models.caregiver_review import CaregiverReview
        if user.profile_role not in (RoleType.FAMILY, RoleType.CAREGIVER):
            return None
        row = (await db.execute(select(CaregiverReview, User).join(User, User.id == CaregiverReview.author_id)
            .where(CaregiverReview.id == report.content_ref, visible('review', CaregiverReview.id)))).first()
        if row is None:
            return None
        review, author = row
        try:
            await accessible_listing(db, review.caregiver_id, user)
        except AppError as error:
            if error.status_code in (403, 404):
                return None
            raise
        return dict(author_user_id=str(author.id), author_name=author.full_name[:120],
                    author_role=author.profile_role.value,
                    content_snapshot={'text': review.comment, 'rating': review.stars}) if export else {}
    if kind == "news":
        if user.profile_role not in (RoleType.ELDER, RoleType.FAMILY):
            return None
        found = await db.scalar(text(
            "SELECT 1 FROM news_items WHERE id=:id AND status='published' AND is_test=false"
        ), {"id": str(report.content_ref)})
        return {} if found else None
    if kind == "caregiver_profile":
        if user.profile_role != RoleType.FAMILY:
            return None
        query = select(CaregiverListing.user_id).join(User).where(
            CaregiverListing.user_id == report.content_ref, CaregiverListing.published.is_(True),
            User.email_verified.is_(True), User.profile_role == RoleType.CAREGIVER,
        )
        query = query.where(visible("caregiver_profile", CaregiverListing.user_id))
        snapshot_key, snapshot_column = "display_name", CaregiverListing.display_name
    else:
        is_photo = kind == "photo"
        model = CirclePhoto if is_photo else CircleMessage
        query = select(model.id).join(Patient, Patient.id == model.patient_id).join(
            PatientMember, PatientMember.patient_id == Patient.id,
        ).where(model.id == report.content_ref, Patient.archived_at.is_(None), PatientMember.user_id == user.id,
                visible("photo" if is_photo else "chat_message", model.id))
        if is_photo:
            query = query.where(or_(
                CirclePhoto.category == 'clinical',
                PatientMember.role.in_((RoleType.FAMILY, RoleType.CAREGIVER, RoleType.ELDER)),
            ))
        else:
            chat_roles = [role for role, allowed in ROLE_CAPABILITIES.items() if 'chat.read' in allowed]
            query = query.where(PatientMember.role.in_(chat_roles))
        if export:
            query = query.join(User, User.id == model.author_id)
        snapshot_key, snapshot_column = ("caption", CirclePhoto.caption) if is_photo else ("text", CircleMessage.text)
    if not export:
        return {} if await db.scalar(query) is not None else None
    row = (await db.execute(query.add_columns(User.id, User.full_name, User.profile_role, snapshot_column))).first()
    if row is None:
        return None
    _, author_id, name, role, content = row
    return dict(author_user_id=str(author_id), author_name=name[:120], author_role=role.value,
                content_snapshot={snapshot_key: content})


@router.post("/reports", status_code=201)
async def create_report(payload: ReportInput, background: BackgroundTasks, user: User = Depends(get_current_user),
                        db: AsyncSession = Depends(get_db)):
    check_rate_limit(("moderation-report", str(user.id)), 8, 60)
    export = payload.content_type != "news"
    target = await visible_target(db, user, payload, export)
    if target is None:
        raise not_found()
    report_id = uuid4()
    db.add(ContentReport(id=report_id, reporter_user_id=user.id, content_type=("message" if payload.content_type == "chat_message" else payload.content_type),
                         content_ref=str(payload.content_ref), reason=payload.reason))
    await db.flush()
    if export:
        # The console deduplicates by canonical item type and source UUID.
        kind = "chat_message" if payload.content_type == "message" else payload.content_type
        await console_delivery.stage(db, 'reports', report_id, dict(
            **target, item_type=kind, source_entity_id=str(payload.content_ref),
            reported_by_user_id=str(user.id), reported_by_name=user.full_name[:120],
            # La consola admite 300 caracteres; el motivo completo queda en la app.
            report_reason=payload.reason[:300], is_safety_report=payload.is_safety_report))

    await db.commit()
    background.add_task(console_delivery.schedule, 'reports', [report_id])

    return {"id": report_id}
