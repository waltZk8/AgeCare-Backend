"""Avatar profesional y certificado con consentimiento, sin acreditación automática."""
import base64
import binascii
import io
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID
import anyio
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import undefer
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.core.rate_limit import simple_rate_limit
from app.models.user import User
from app.models.enums import RoleType
from app.models.marketplace import CaregiverListing
from app.models.product import ProfessionalAsset
from app.models.shared_care import PhotoStorageLock
from app.features.marketplace import market_user, confirmed, family_visible
from app.features.shared_care import normalize_photo, photo_workers

router=APIRouter(prefix='/marketplace', tags=['professional-assets'])
LIMIT=2*1024*1024

class AssetInput(BaseModel):
    model_config=ConfigDict(extra='forbid')
    media_type: Literal['image/jpeg','image/png','image/webp','application/pdf']
    content_base64: str=Field(min_length=4,max_length=2800000)
    share_with_families: bool=False


def normalize_document(raw):
    from pypdf import PdfReader, PdfWriter
    try:
        reader=PdfReader(io.BytesIO(raw),strict=True)
        if reader.is_encrypted or not 1<=len(reader.pages)<=10:
            raise ValueError()
        writer=PdfWriter()
        for page in reader.pages:
            clean=writer.add_page(page)
            for key in ('/AA','/Annots'):
                if key in clean:
                    del clean[key]
        out=io.BytesIO();writer.write(out)
        result=out.getvalue()
        if len(result)>LIMIT:
            raise ValueError()
        return result
    except Exception:
        raise AppError(422,'INVALID_DOCUMENT','Usa un PDF no cifrado de hasta 10 páginas y 2 MB, o una imagen válida.') from None


async def caregiver(user):
    if user.profile_role != RoleType.CAREGIVER:
        raise forbidden()
    confirmed(user)


@router.get('/profile/assets')
async def own_assets(response:Response, db=Depends(get_db), user=Depends(market_user)):
    await caregiver(user)
    rows=await db.scalars(select(ProfessionalAsset).where(ProfessionalAsset.user_id==user.id))
    response.headers['Cache-Control']='private, no-store'
    return {'items':[{'kind':r.kind,'media_type':r.media_type,'updated_at':r.updated_at,'share_with_families':r.share_with_families,'verification_status':'not_verified'} for r in rows]}


@router.put('/profile/assets/{kind}', dependencies=[Depends(simple_rate_limit(max_requests=4,window_seconds=60))])
async def upload(kind:Literal['avatar','certificate'], request:Request, db=Depends(get_db), user=Depends(market_user)):
    await caregiver(user)
    body=bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>3*1024*1024:
            raise AppError(413,'ASSET_TOO_LARGE','El archivo supera el tamaño permitido.')
        body.extend(chunk)
    try:
        payload=AssetInput.model_validate_json(bytes(body))
        raw=base64.b64decode(payload.content_base64,validate=True)
    except (ValidationError,ValueError,binascii.Error):
        raise AppError(422,'INVALID_ASSET','Revisa el formato del archivo.') from None
    if not raw or len(raw)>LIMIT:
        raise AppError(413,'ASSET_TOO_LARGE','El máximo por archivo es 2 MB.')
    if payload.media_type=='application/pdf':
        if kind!='certificate' or not raw.startswith(b'%PDF-'):
            raise AppError(422,'INVALID_ASSET','La foto de perfil debe ser una imagen.')
        content=await anyio.to_thread.run_sync(normalize_document,raw,limiter=photo_workers)
        mime='application/pdf'
    else:
        content=await anyio.to_thread.run_sync(normalize_photo,raw,limiter=photo_workers)
        mime='image/jpeg'
    await db.scalar(select(User.id).where(User.id==user.id).with_for_update())
    lock=await db.scalar(select(PhotoStorageLock.id).where(PhotoStorageLock.id==1).with_for_update())
    if lock is None:
        raise AppError(503,'ASSET_STORAGE_UNAVAILABLE','El almacenamiento no está listo.')
    total=await db.scalar(select(func.coalesce(func.sum(func.length(ProfessionalAsset.content)),0)))
    previous=await db.scalar(select(func.length(ProfessionalAsset.content)).where(ProfessionalAsset.user_id==user.id,ProfessionalAsset.kind==kind))
    if int(total)-int(previous or 0)+len(content)>50*1024*1024:
        raise AppError(409,'ASSET_STORAGE_LIMIT','Se alcanzó el espacio de documentos del piloto.')
    row=await db.get(ProfessionalAsset,(user.id,kind))
    if row is None:
        row=ProfessionalAsset(user_id=user.id,kind=kind);db.add(row)
    row.content,row.media_type=content,mime
    row.share_with_families=kind=='avatar' or payload.share_with_families
    row.updated_at=datetime.now(timezone.utc)
    await db.commit()
    return {'kind':kind,'verification_status':'not_verified','share_with_families':row.share_with_families}


@router.get('/profile/assets/{kind}')
async def own_asset(kind:Literal['avatar','certificate'], response:Response, db=Depends(get_db), user=Depends(market_user)):
    await caregiver(user)
    return await read_asset(db,user.id,kind,response)


async def read_asset(db,user_id,kind,response):
    row=await db.scalar(select(ProfessionalAsset).options(undefer(ProfessionalAsset.content)).where(ProfessionalAsset.user_id==user_id,ProfessionalAsset.kind==kind))
    if row is None:
        raise not_found()
    response.headers['Cache-Control']='private, no-store'
    return {'content_base64':base64.b64encode(row.content).decode(),'media_type':row.media_type,'verification_status':'not_verified'}


@router.get('/caregivers/{caregiver_id}/assets/{kind}')
async def shared_asset(caregiver_id:UUID,kind:Literal['avatar','certificate'],response:Response,db=Depends(get_db),user=Depends(market_user)):
    if user.profile_role!=RoleType.FAMILY:
        raise forbidden()
    if kind=='certificate':
        confirmed(user)
    exists=await db.scalar(select(CaregiverListing.user_id).join(User,User.id==CaregiverListing.user_id).join(ProfessionalAsset,ProfessionalAsset.user_id==User.id).where(User.id==caregiver_id,User.email_verified.is_(True),User.profile_role==RoleType.CAREGIVER,CaregiverListing.published.is_(True),ProfessionalAsset.kind==kind,ProfessionalAsset.share_with_families.is_(True),*await family_visible(db,CaregiverListing.user_id)))
    if exists is None:
        raise not_found()
    return await read_asset(db,caregiver_id,kind,response)


@router.delete('/profile/assets/{kind}',status_code=204)
async def remove_asset(kind:Literal['avatar','certificate'],db=Depends(get_db),user=Depends(market_user)):
    await caregiver(user)
    row=await db.get(ProfessionalAsset,(user.id,kind))
    if row:
        await db.delete(row);await db.commit()
