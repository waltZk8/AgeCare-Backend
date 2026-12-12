"""Read-only projections for the selected, authorized circle.

Todo lo que ve el asistente sale de aquí. Cada consulta filtra por la ficha
elegida y comprueba el permiso del perfil en el mismo lugar, para que ningún
camino de respuesta pueda saltarse la regla.
"""
import json
import re
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace

from sqlalchemy import or_, select

from app.core.capabilities import capabilities
from app.features.moderation_removals import visible
from app.features.routine import SANTIAGO
from app.features.vitals import UNITS
from app.models.care_note import CareNote
from app.models.circle import CircleMessage
from app.models.dose_alert import DoseAlert
from app.models.enums import RoleType
from app.models.medication import Medication, ScheduledDose
from app.models.patient_member import PatientMember
from app.models.routine import RoutineActivity
from app.models.shared_care import CareControl, CirclePhoto, ControlAttachment
from app.models.user import User
from app.models.vital import VitalReading

# Permiso que exige cada área. Medicamentos y signos los ve todo integrante,
# igual que en sus apartados de la aplicación.
AREA_CAPABILITY = {
    'profile': 'profile.read', 'controls': 'controls.read', 'documents': 'controls.read',
    'observations': 'care_notes.read', 'alerts': 'dose_alerts.read', 'routine': 'routine.read',
    'mood': 'mood.read',
}

# Lo que pueden ver todos los perfiles: límite de las respuestas en el chat común.
SHARED = frozenset.intersection(*(
    frozenset(capabilities(SimpleNamespace(role=role, is_owner=False))) for role in RoleType))


def can(allowed, area):
    return area not in AREA_CAPABILITY or AREA_CAPABILITY[area] in allowed


def utc_value(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def local(value):
    return utc_value(value).astimezone(SANTIAGO)


def local_stamp(value):
    return local(value).isoformat(timespec='minutes')


def day_start(day):
    return datetime.combine(day, time.min, tzinfo=SANTIAGO).astimezone(timezone.utc)


def ref(kind, identifier, label):
    return {'kind': kind, 'id': str(identifier), 'label': label[:120]}


PRIVATE = re.compile(
    r"[\w.+%-]+@[\w.-]+|https?://\S+|\b[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}\b"
    r"|(?<!\w)(?!\d{4}-\d{2}-\d{2})\+?\d(?:[ ().-]*\d){7,14}(?!\d)"
    r"|\b(?:calle|avenida|av\.|pasaje|domicilio|direcci[oó]n|contrase[ñn]a|clave|token)\s*[:=]?\s+[^\n;]+"
    r"|\b[\wáéíóúñ]+\s+#\d+\b",
    re.I,
)


def redact(text):
    return PRIVATE.sub('[omitido]', text)


def name_pattern(names):
    """Nombres de la ficha y del círculo, que no salen hacia el proveedor."""
    parts = set()
    for name in names:
        if name and name.strip():
            parts.add(name.strip())
            parts.update(word for word in name.split() if len(word) >= 3 and word[0].isupper())
    if not parts:
        return None
    return re.compile(r'(?<!\w)(?:' + '|'.join(map(re.escape, sorted(parts, key=len, reverse=True))) + r')(?!\w)')


def scrub(text, pattern):
    text = redact(text)
    return pattern.sub('[persona]', text) if pattern else text


def compact(context, pattern=None):
    """Bound serialized JSON without breaking records, preserve earliest entries."""
    def clean(value):
        if isinstance(value, str):
            return scrub(value, pattern)[:400]
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value

    result = clean(context)
    lists = [v for v in result.values() if isinstance(v, list)]
    lists.append(result['rutina_registrada']['actividades'])
    while len(json.dumps(result, ensure_ascii=False)) > 6000 and any(lists):
        largest = max((items for items in lists if items), key=lambda items: len(json.dumps(items)))
        largest.pop()
        result['contexto_parcial'] = True
    return result


async def member_names(db, patient_id):
    rows = await db.execute(select(User.full_name).join(PatientMember, PatientMember.user_id == User.id)
                            .where(PatientMember.patient_id == patient_id).limit(30))
    return [row[0] for row in rows]


async def doses(db, patient_id, start, end, limit=1500):
    return list(await db.scalars(select(ScheduledDose).where(
        ScheduledDose.patient_id == patient_id, ScheduledDose.status != 'cancelled',
        ScheduledDose.scheduled_at >= day_start(start), ScheduledDose.scheduled_at < day_start(end))
        .order_by(ScheduledDose.scheduled_at, ScheduledDose.id).limit(limit)))


async def active_plans(db, patient_id, today, limit=20):
    return list(await db.scalars(select(Medication).where(
        Medication.patient_id == patient_id, Medication.discontinued_at.is_(None),
        or_(Medication.end_date.is_(None), Medication.end_date >= today))
        .order_by(Medication.start_date, Medication.id).limit(limit)))


async def observations(db, patient_id, allowed, start, end, limit=30):
    if not can(allowed, 'observations'):
        return []
    return list(await db.scalars(select(CareNote).where(
        CareNote.patient_id == patient_id,
        CareNote.occurred_at >= day_start(start), CareNote.occurred_at < day_start(end))
        .order_by(CareNote.occurred_at.desc(), CareNote.id).limit(limit)))


async def alerts(db, patient_id, allowed, start, end, limit=30):
    """Pares (alerta, toma relacionada o None)."""
    if not can(allowed, 'alerts'):
        return []
    rows = await db.execute(select(DoseAlert, ScheduledDose).outerjoin(
        ScheduledDose, (ScheduledDose.id == DoseAlert.dose_id) & (ScheduledDose.patient_id == DoseAlert.patient_id))
        .where(DoseAlert.patient_id == patient_id,
               DoseAlert.detected_at >= day_start(start), DoseAlert.detected_at < day_start(end))
        .order_by(DoseAlert.detected_at.desc(), DoseAlert.id).limit(limit))
    return [(row[0], row[1]) for row in rows]


async def vital_readings(db, patient_id, start, end, limit=3000):
    return list(await db.scalars(select(VitalReading).where(
        VitalReading.patient_id == patient_id,
        VitalReading.type.in_(tuple(UNITS)),
        VitalReading.measured_at >= day_start(start), VitalReading.measured_at < day_start(end))
        .order_by(VitalReading.measured_at.desc(), VitalReading.id).limit(limit)))


async def controls(db, patient_id, allowed, start, end, limit=30):
    if not can(allowed, 'controls'):
        return []
    return list(await db.scalars(select(CareControl).where(
        CareControl.patient_id == patient_id,
        CareControl.control_date >= start, CareControl.control_date < end)
        .order_by(CareControl.control_date.desc(), CareControl.id).limit(limit)))


async def documents(db, patient_id, allowed, start, end, limit=20):
    """Solo nombre y fecha: el contenido de los archivos no se lee."""
    if not can(allowed, 'documents'):
        return []
    files = await db.execute(select(ControlAttachment.id, ControlAttachment.filename, CareControl.control_date)
        .join(CareControl, (CareControl.id == ControlAttachment.control_id)
              & (CareControl.patient_id == ControlAttachment.patient_id))
        .where(ControlAttachment.patient_id == patient_id, visible('photo', ControlAttachment.id),
               CareControl.control_date >= start, CareControl.control_date < end)
        .order_by(CareControl.control_date.desc(), ControlAttachment.id).limit(limit))
    result = [(row[0], row[1], row[2]) for row in files]
    if 'clinical_photos.read' in allowed:
        photos = await db.execute(select(CirclePhoto.id, CirclePhoto.caption, CirclePhoto.created_at)
            .where(CirclePhoto.patient_id == patient_id, CirclePhoto.category == 'clinical',
                   visible('photo', CirclePhoto.id),
                   CirclePhoto.created_at >= day_start(start), CirclePhoto.created_at < day_start(end))
            .order_by(CirclePhoto.created_at.desc(), CirclePhoto.id).limit(limit))
        result += [(row[0], 'Foto clínica: ' + row[1], local(row[2]).date()) for row in photos]
    return sorted(result, key=lambda item: item[2], reverse=True)[:limit]


async def moods(db, patient_id, allowed, start, end, limit=200):
    if not can(allowed, 'mood'):
        return []
    rows = await db.execute(select(CircleMessage.mood, CircleMessage.created_at).where(
        CircleMessage.patient_id == patient_id, CircleMessage.author_role == RoleType.ELDER,
        visible('chat_message', CircleMessage.id), CircleMessage.mood.is_not(None),
        CircleMessage.created_at >= day_start(start), CircleMessage.created_at < day_start(end))
        .order_by(CircleMessage.created_at.desc(), CircleMessage.id.desc()).limit(limit))
    return [(row[0], row[1]) for row in rows]


async def activities(db, patient_id, allowed, start, end, limit=500):
    if not can(allowed, 'routine'):
        return []
    return list(await db.scalars(select(RoutineActivity).where(
        RoutineActivity.patient_id == patient_id,
        RoutineActivity.scheduled_at >= day_start(start), RoutineActivity.scheduled_at < day_start(end))
        .order_by(RoutineActivity.scheduled_at, RoutineActivity.id).limit(limit)))


def observation_label(note):
    kind = f'Incidente ({note.incident_type})' if note.kind == 'incident' else 'Relevo de turno'
    return f'{kind} del {local(note.occurred_at):%d/%m}'


def alert_label(alert, dose):
    if alert.kind == 'dose':
        what = 'Toma sin confirmar' + (f': {dose.name}' if dose else '')
    elif alert.kind == 'vital':
        what = 'Signo vital fuera de rango'
    else:
        what = 'Caída (simulación)'
    return f'{what}, {local(alert.detected_at):%d/%m %H:%M}'


def vital_entry(reading):
    return {'tipo': reading.type, 'valor': reading.value, 'unidad': UNITS.get(reading.type, reading.unit),
            'fecha': local_stamp(reading.measured_at),
            'origen': 'simulación' if reading.source == 'simulator' else 'sin verificación clínica'}


async def circle_context(db, patient, membership, now, allowed, period=None):
    """Datos mínimos para preguntas abiertas. Sin nombres ni datos de contacto."""
    pid = patient.id
    today = now.date()
    dob = patient.birth_date
    age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
    data = {'ahora_santiago': local_stamp(now), 'rol_consultante': membership.role.value,
            'puede_invitar': membership.is_owner and membership.role == RoleType.FAMILY}
    references = []
    if can(allowed, 'profile'):
        data['ficha'] = {'edad': age}
        if patient.sex:
            data['ficha']['sexo'] = patient.sex.value
    members = await db.execute(select(PatientMember.role).where(PatientMember.patient_id == pid).limit(12))
    data['miembros'] = [{'rol': row[0].value} for row in members]
    data['planes'] = [{'medicina': p.name, 'horarios': p.times, 'dias_lunes_cero': p.days_of_week,
                       'desde': p.start_date.isoformat(), 'hasta': p.end_date.isoformat() if p.end_date else None}
                      for p in await active_plans(db, pid, today, 12)]
    data['tomas'] = [{'medicina': d.name, 'hora': local_stamp(d.scheduled_at), 'estado': d.status}
                     for d in await doses(db, pid, today, today + timedelta(days=7), 24)]
    start, end = (period.start, period.end) if period else (today - timedelta(days=6), today + timedelta(days=1))
    data['periodo_consultado'] = {'desde': start.isoformat(), 'hasta_antes_de': end.isoformat()}
    past = [d for d in await doses(db, pid, start, end) if utc_value(d.scheduled_at) <= now]
    if past:
        data['tomas_del_periodo'] = {status: sum(1 for d in past if d.status == status)
                                     for status in ('taken', 'omitted', 'pending')}
    mood_rows = await moods(db, pid, allowed, today - timedelta(days=29), today + timedelta(days=1), 1)
    if mood_rows:
        data['animo_compartido'] = {'estado': mood_rows[0][0], 'fecha': local_stamp(mood_rows[0][1])}
    signs = []
    for kind in UNITS:
        reading = await db.scalar(select(VitalReading).where(VitalReading.patient_id == pid, VitalReading.type == kind)
                                  .order_by(VitalReading.measured_at.desc(), VitalReading.id.desc()).limit(1))
        if reading:
            signs.append(vital_entry(reading))
            references.append(ref('vital', reading.id, f'Signo {kind} del {local(reading.measured_at):%d/%m}'))
    if signs:
        data['signos'] = signs
    month = today - timedelta(days=29)
    since, until = (start, end) if period else (month, today + timedelta(days=1))
    notes = await observations(db, pid, allowed, since, until, 8)
    if notes:
        data['observaciones'] = [{'fecha': local_stamp(n.occurred_at), 'tipo': n.incident_type or 'relevo',
                                  'texto': n.body[:300]} for n in notes]
        references += [ref('observation', n.id, observation_label(n)) for n in notes]
    found = await alerts(db, pid, allowed, since, until, 8)
    if found:
        data['alertas'] = [{'detalle': alert_label(a, d), 'atendida': a.attended_at is not None} for a, d in found]
        references += [ref('alert', a.id, alert_label(a, d)) for a, d in found]
    files = await documents(db, pid, allowed, since, until, 8)
    if files:
        data['documentos'] = [{'nombre': name, 'fecha': day.isoformat()} for _, name, day in files]
        references += [ref('document', identifier, name) for identifier, name, _ in files]
    return data, references


async def referenced_item(db, patient_id, allowed, kind, identifier):
    """El registro sobre el que se pregunta, solo si es de esta ficha y visible."""
    if kind == 'vital':
        row = await db.scalar(select(VitalReading).where(
            VitalReading.id == identifier, VitalReading.patient_id == patient_id,
            VitalReading.type.in_(tuple(UNITS))))
        return (vital_entry(row), ref(kind, row.id, f'Signo {row.type}')) if row else None
    if kind == 'medication':
        row = await db.scalar(select(ScheduledDose).where(
            ScheduledDose.id == identifier, ScheduledDose.patient_id == patient_id))
        if row:
            return ({'medicina': row.name, 'dosis': row.dose, 'indicaciones': row.instructions,
                     'hora': local_stamp(row.scheduled_at), 'estado': row.status, 'motivo': row.reason},
                    ref(kind, row.id, f'Toma de {row.name}'))
        row = await db.scalar(select(Medication).where(
            Medication.id == identifier, Medication.patient_id == patient_id))
        return ({'medicina': row.name, 'dosis': row.dose, 'indicaciones': row.instructions,
                 'horarios': row.times, 'suspendido': row.discontinued_at is not None},
                ref(kind, row.id, f'Plan de {row.name}')) if row else None
    if kind == 'observation' and can(allowed, 'observations'):
        row = await db.scalar(select(CareNote).where(CareNote.id == identifier, CareNote.patient_id == patient_id))
        return ({'fecha': local_stamp(row.occurred_at), 'tipo': row.incident_type or 'relevo', 'texto': row.body},
                ref(kind, row.id, observation_label(row))) if row else None
    if kind == 'alert' and can(allowed, 'alerts'):
        row = await db.scalar(select(DoseAlert).where(DoseAlert.id == identifier, DoseAlert.patient_id == patient_id))
        if row is None:
            return None
        dose = await db.scalar(select(ScheduledDose).where(
            ScheduledDose.id == row.dose_id, ScheduledDose.patient_id == patient_id)) if row.dose_id else None
        return ({'detalle': alert_label(row, dose), 'atendida': row.attended_at is not None},
                ref(kind, row.id, alert_label(row, dose)))
    if kind == 'document' and can(allowed, 'documents'):
        row = await db.scalar(select(CareControl).where(
            CareControl.id == identifier, CareControl.patient_id == patient_id))
        if row:
            return ({'fecha': row.control_date.isoformat(), 'tipo': row.kind, 'notas': row.notes},
                    ref(kind, row.id, f'Registro del {row.control_date:%d/%m/%Y}'))
        row = await db.scalar(select(ControlAttachment).where(
            ControlAttachment.id == identifier, ControlAttachment.patient_id == patient_id,
            visible('photo', ControlAttachment.id)))
        return ({'nombre': row.filename, 'contenido': 'no disponible para el asistente'},
                ref(kind, row.id, row.filename)) if row else None
    return None
