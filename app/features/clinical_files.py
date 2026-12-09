"""Private clinical attachments. Validate structure; never render documents."""
import hashlib
import io
from pathlib import PurePosixPath
import re
import stat
import unicodedata
from urllib.parse import quote
from uuid import UUID
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone

import anyio
from fastapi import BackgroundTasks, APIRouter, Depends, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import undefer
from app.api.deps import get_current_user
from app.core.database import get_db
from app.core.exceptions import AppError, forbidden, not_found
from app.features.circle_router import member
from app.features.moderation_removals import visible
from app.core.capabilities import capabilities, require_capability
from app.features.shared_care import normalize_photo
from app.features.push import notify_members
from app.models.shared_care import CareControl, ControlAttachment, PhotoStorageLock

router = APIRouter(prefix='/patients/{patient_id}/controls/{control_id}/attachments', tags=['clinical-files'])
MAX_FILE = 5 * 1024 * 1024
CIRCLE_LIMIT = 50 * 1024 * 1024
GLOBAL_LIMIT = 150 * 1024 * 1024
workers = anyio.CapacityLimiter(2)


def invalid_document():
    return AppError(422, 'INVALID_CLINICAL_FILE', 'Usa JPEG, PNG, WebP, PDF no cifrado o DOCX sin macros, hasta 5 MB. El contenido debe coincidir con el formato.')


def _xml(raw):
    if len(raw) > 8*1024*1024 or b'<!DOCTYPE' in raw.replace(b'\x00',b'').upper() or b'<!ENTITY' in raw.replace(b'\x00',b'').upper():
        raise ValueError('xml')
    return ET.fromstring(raw)


def _docx(raw):
    total = 0
    entries = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        if not 3 <= len(infos) <= 512:
            raise ValueError('entries')
        for item in infos:
            path = PurePosixPath(item.filename)
            name = item.filename.lower()
            mode = item.external_attr >> 16
            if (path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name
                or name in entries or item.flag_bits & 1 or stat.S_ISLNK(mode)
                or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or item.file_size > 8*1024*1024 or item.file_size > max(1,item.compress_size)*100
                ):
                raise ValueError('unsafe zip')
            if any(part in name for part in ('vbaproject', '/vba', '/activex/', '/embeddings/')):
                raise AppError(422, 'CLINICAL_DOCX_ACTIVE', 'El Word contiene macros u objetos incrustados. Guarda una copia DOCX sin ese contenido.')
            total += item.file_size
            if total > 25*1024*1024:
                raise ValueError('expanded size')
            # Bound actual output too, rather than trusting the central directory.
            data = bytearray()
            with archive.open(item) as stream:
                while chunk := stream.read(65536):
                    if len(data)+len(chunk) > 8*1024*1024:
                        raise ValueError('expanded entry')
                    data.extend(chunk)
            entries[name] = bytes(data)
        types = _xml(entries['[content_types].xml'])
        if types.tag != '{http://schemas.openxmlformats.org/package/2006/content-types}Types':
            raise ValueError('content types')
        if any('macro' in value.lower() or 'vba' in value.lower() for node in types.iter() for value in node.attrib.values()):
            raise ValueError('macro')
        main = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'
        if not any(node.attrib.get('PartName') == '/word/document.xml' and node.attrib.get('ContentType') == main for node in types):
            raise ValueError('not word document')
        rels = _xml(entries['_rels/.rels'])
        if rels.tag != '{http://schemas.openxmlformats.org/package/2006/relationships}Relationships':
            raise ValueError('relationships')
        if not any(node.attrib.get('Type','').endswith('/officeDocument') and
                   node.attrib.get('Target','').lstrip('/') == 'word/document.xml' and
                   node.attrib.get('TargetMode') != 'External' for node in rels):
            raise ValueError('main relationship')
        for filename, parts in entries.items():
            if not filename.endswith('.rels'):
                continue
            for rel in _xml(parts):
                kind = rel.attrib.get('Type', '').rsplit('/', 1)[-1].lower()
                if kind in {'oleobject', 'package', 'attachedtemplate', 'vbaproject', 'control', 'altchunk', 'afchunk'} or (
                    rel.attrib.get('TargetMode', '').lower() == 'external' and kind != 'hyperlink'
                ):
                    raise AppError(422, 'CLINICAL_DOCX_ACTIVE', 'El Word contiene objetos incrustados o referencias activas.')
        document = _xml(entries['word/document.xml'])
        if document.tag != '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document' or document.find('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}body') is None:
            raise ValueError('document root')


def _pdf(raw):
    from pypdf import PdfReader, apply_configuration
    eof = raw.rfind(b'%%EOF', max(0, len(raw) - 1024))
    if not re.match(rb'%PDF-[12]\.[0-9]', raw) or eof < 0:
        raise ValueError('pdf structure')
    end = eof + len(b'%%EOF')
    if raw[end:end + 2] == b'\r\n':
        end += 2
    elif raw[end:end + 1] in (b'\r', b'\n'):
        end += 1
    raw = raw[:end]
    names = re.sub(rb'#([0-9a-fA-F]{2})', lambda m: bytes([int(m[1],16)]),raw)
    if len(re.findall(rb'/Type\s*/(?:ObjStm|XRef)\b', names)) > 32:
        raise ValueError('compressed object count')
    with apply_configuration(maximum_declared_stream_length=8*1024*1024,
            zlib_maximum_output_length=4*1024*1024, lzw_maximum_output_length=4*1024*1024,
            run_length_maximum_output_length=4*1024*1024,
            stream_decoding_work_maximum_length=8*1024*1024,
            array_maximum_element_count=10000, dictionary_maximum_element_count=10000,
            page_tree_maximum_entries=1000, page_tree_maximum_depth=32):
        reader = PdfReader(io.BytesIO(raw),strict=True,root_object_recovery_limit=2000)
        if reader.is_encrypted:
            raise AppError(422, 'CLINICAL_PDF_ENCRYPTED', 'El PDF tiene clave. Selecciona un PDF sin cifrado.')
        if reader.trailer['/Root'].get('/Type') != '/Catalog' or not 1 <= len(reader.pages) <= 1000:
            raise ValueError('invalid pdf')
        # Inspect reachable dictionaries, including compressed objects, without
        # decoding page content. Refuse scripts, executable actions and embedded files.
        from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject
        seen = set()
        objects = [reader.trailer]
        inspected = 0
        denied_keys = {'/AA', '/JS', '/JavaScript', '/EmbeddedFiles', '/EF',
                       '/RichMedia', '/XFA', '/Launch', '/3DD'}
        denied_actions = {'/JavaScript', '/Launch', '/SubmitForm', '/ImportData',
                          '/Rendition', '/GoToE', '/GoToR', '/Sound', '/Movie'}
        while objects:
            value = objects.pop()
            inspected += 1
            if inspected > 50000:
                raise ValueError('object limit')
            if isinstance(value, IndirectObject):
                key = (value.idnum, value.generation)
                if key not in seen:
                    seen.add(key)
                    objects.append(value.get_object())
            elif isinstance(value, DictionaryObject):
                opening = value.get('/OpenAction')
                if isinstance(opening, IndirectObject):
                    opening = opening.get_object()
                automatic = isinstance(opening, DictionaryObject) and opening.get('/S') != '/GoTo'
                if (automatic or denied_keys.intersection(value) or str(value.get('/S')) in denied_actions or
                        value.get('/Subtype') == '/FileAttachment'):
                    raise AppError(422, 'CLINICAL_PDF_ACTIVE', 'El PDF contiene acciones o archivos incrustados.')
                objects.extend(value.values())
            elif isinstance(value, ArrayObject):
                objects.extend(value)
        return raw


def validate_file(raw, filename):
    if not raw or len(raw) > MAX_FILE:
        raise invalid_document()
    name = PurePosixPath(filename.replace('\\','/')).name
    name = ''.join(c for c in unicodedata.normalize('NFC',name) if c.isalnum() or c in ' ._-').strip(' .')
    suffix = PurePosixPath(name).suffix.lower()
    try:
        if raw.startswith(b'%PDF-') and suffix == '.pdf':
            media, extension, content = 'application/pdf', '.pdf', _pdf(raw)
        elif raw.startswith(b'PK\x03\x04') and suffix == '.docx':
            _docx(raw)
            media, extension, content = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', '.docx', raw
        elif suffix in ('.jpg','.jpeg','.png','.webp'):
            from PIL import Image
            with Image.open(io.BytesIO(raw)) as image:
                expected = {'.jpg':'JPEG','.jpeg':'JPEG','.png':'PNG','.webp':'WEBP'}[suffix]
                if image.format != expected:
                    raise ValueError('image type')
            media, extension, content = 'image/jpeg', '.jpg', normalize_photo(raw)
        else:
            raise ValueError('file type')
        stem = PurePosixPath(name).stem.strip(' .')[:100] or 'archivo'
        return content, stem+extension, media
    except AppError:
        raise
    except Exception:
        raise invalid_document() from None


async def record_access(db, patient, record, user, *, write=False, lock=False):
    membership = await member(db,patient,user)
    query = select(CareControl).where(CareControl.patient_id==patient,CareControl.id==record)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = await db.scalar(query)
    if row is None:
        raise not_found()
    if write:
        require_capability(membership, 'clinical_photos.write')
        if row.author_id != user.id:
            raise forbidden('Solo el autor puede modificar los adjuntos del registro.')
    return row


def metadata(row):
    return dict(attachment_id=row.id,filename=row.filename,media_type=row.media_type,
                byte_size=row.byte_size,created_at=row.created_at)


@router.get('')
async def listing(patient_id:UUID, control_id:UUID, response:Response, db=Depends(get_db), user=Depends(get_current_user)):
    row = await record_access(db,patient_id,control_id,user)
    files = await db.scalars(select(ControlAttachment).where(ControlAttachment.control_id==control_id,
        ControlAttachment.patient_id==patient_id,visible('photo',ControlAttachment.id)).order_by(ControlAttachment.created_at,ControlAttachment.id))
    response.headers['Cache-Control']='private, no-store'
    return dict(items=[metadata(f) for f in files],version=row.version,can_edit=row.author_id==user.id and 'clinical_photos.write' in capabilities(await member(db,patient_id,user)))


@router.post('',status_code=201)
async def upload(patient_id:UUID, control_id:UUID, request:Request, background_tasks: BackgroundTasks, filename:str=Query(...,min_length=1,max_length=240),
                 version:int=Query(...,ge=1), client_id:UUID=Query(...), db=Depends(get_db), user=Depends(get_current_user)):
    await record_access(db,patient_id,control_id,user,write=True)
    declared = request.headers.get('content-length')
    if declared and (not declared.isdigit() or int(declared)>MAX_FILE):
        raise AppError(413,'CLINICAL_FILE_SIZE','El archivo supera los 5 MB.')
    body=bytearray()
    async for chunk in request.stream():
        if len(body)+len(chunk)>MAX_FILE:
            raise AppError(413,'CLINICAL_FILE_SIZE','El archivo supera los 5 MB.')
        body.extend(chunk)
    raw=bytes(body)
    content,name,media=await anyio.to_thread.run_sync(validate_file,raw,filename,limiter=workers)
    lock=await db.scalar(select(PhotoStorageLock.id).where(PhotoStorageLock.id==1).with_for_update())
    if lock is None:
        raise AppError(503,'CLINICAL_STORAGE_UNAVAILABLE','El almacenamiento de adjuntos no está listo.')
    row=await record_access(db,patient_id,control_id,user,write=True,lock=True)
    digest=hashlib.sha256(raw).hexdigest()
    existing=await db.scalar(select(ControlAttachment).where(ControlAttachment.control_id==control_id,ControlAttachment.client_id==client_id))
    if existing:
        if existing.source_hash!=digest:
            raise AppError(409,'ATTACHMENT_CHANGED','El identificador corresponde a otro archivo.')
        return {**metadata(existing),'version':row.version}
    if row.version!=version:
        raise AppError(409,'CONTROL_CHANGED','El registro cambió. Actualiza antes de adjuntar.')
    count=await db.scalar(select(func.count()).select_from(ControlAttachment).where(ControlAttachment.control_id==control_id))
    if count>=5:
        raise AppError(409,'ATTACHMENT_COUNT','Este registro alcanzó el límite de 5 archivos.')
    circle=await db.scalar(select(func.coalesce(func.sum(ControlAttachment.byte_size),0)).where(ControlAttachment.patient_id==patient_id))
    total=await db.scalar(select(func.coalesce(func.sum(ControlAttachment.byte_size),0)))
    if circle+len(content)>CIRCLE_LIMIT:
        raise AppError(409,'ATTACHMENT_CIRCLE_QUOTA','Se alcanzaron los 50 MB de adjuntos del círculo.')
    if total+len(content)>GLOBAL_LIMIT:
        raise AppError(409,'ATTACHMENT_GLOBAL_QUOTA','Se alcanzaron los 150 MB de adjuntos del sistema.')
    file=ControlAttachment(control_id=control_id,patient_id=patient_id,client_id=client_id,filename=name,
        media_type=media,byte_size=len(content),source_hash=digest,content=content)
    db.add(file)
    row.version+=1
    row.edited_at,row.edited_by_id=datetime.now(timezone.utc),user.id
    await db.commit()
    await db.refresh(file)
    background_tasks.add_task(notify_members,patient_id,user.id,'controls.read','document',resource_id=file.id)
    return {**metadata(file),'version':row.version}


@router.get('/{attachment_id}')
async def download(patient_id:UUID, control_id:UUID, attachment_id:UUID, db=Depends(get_db), user=Depends(get_current_user)):
    await record_access(db,patient_id,control_id,user)
    file=await db.scalar(select(ControlAttachment).options(undefer(ControlAttachment.content)).where(
        ControlAttachment.id==attachment_id,ControlAttachment.control_id==control_id,ControlAttachment.patient_id==patient_id,visible('photo',ControlAttachment.id)))
    if file is None:
        raise not_found()
    return Response(file.content,media_type=file.media_type,headers={'Cache-Control':'private, no-store',
        'Content-Disposition':f"attachment; filename=\"archivo{PurePosixPath(file.filename).suffix}\"; filename*=UTF-8''{quote(file.filename,safe='')}",
        'X-Content-Type-Options':'nosniff','Content-Security-Policy':'sandbox'})


@router.delete('/{attachment_id}',status_code=204)
async def remove(patient_id:UUID, control_id:UUID, attachment_id:UUID, version:int=Query(...,ge=1),db=Depends(get_db),user=Depends(get_current_user)):
    row=await record_access(db,patient_id,control_id,user,write=True,lock=True)
    if row.version!=version:
        raise AppError(409,'CONTROL_CHANGED','El registro cambió. Actualiza antes de borrar.')
    file=await db.scalar(select(ControlAttachment).where(ControlAttachment.id==attachment_id,
        ControlAttachment.control_id==control_id,ControlAttachment.patient_id==patient_id))
    if file is None:
        raise not_found()
    await db.delete(file)
    row.version+=1
    row.edited_at,row.edited_by_id=datetime.now(timezone.utc),user.id
    await db.commit()
