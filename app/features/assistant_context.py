"""Read-only projections for the selected, authorized circle."""
import json
import re
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import or_, select

from app.features.routine import SANTIAGO
from app.features.vitals import UNITS
from app.models.circle import CircleMessage
from app.models.enums import RoleType
from app.models.medication import Medication, ScheduledDose
from app.models.patient_member import PatientMember
from app.models.user import User
from app.models.vital import VitalReading
from app.features.moderation_removals import visible


def local_stamp(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(SANTIAGO).isoformat(timespec='minutes')


PRIVATE = re.compile(
    r"[\w.+%-]+@[\w.-]+|https?://\S+|\b[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}\b"
    r"|(?<!\w)(?!\d{4}-\d{2}-\d{2})\+?\d(?:[ ().-]*\d){7,14}(?!\d)"
    r"|\b(?:calle|avenida|av\.|pasaje|domicilio|direcci[oó]n|contrase[ñn]a|clave|token)\s*[:=]?\s+[^\n;]+"
    r"|\b[\wáéíóúñ]+\s+#\d+\b",
    re.I,
)


def redact(text):
    return PRIVATE.sub('[omitido]', text)


def compact(context):
    """Bound serialized JSON without breaking records, preserve earliest entries."""
    def clean(value):
        if isinstance(value, str):
            return redact(value)[:400]
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [clean(v) for v in value]
        return value

    result = clean(context)
    lists = [v for v in result.values() if isinstance(v, list)]
    lists.append(result['rutina_registrada']['actividades'])
    while len(json.dumps(result, ensure_ascii=False)) > 6000:
        largest = max((items for items in lists if items), key=lambda items: len(json.dumps(items)))
        largest.pop()
        result['contexto_parcial'] = True
    return result


async def circle_context(db, patient, membership, now):
    pid = patient.id
    today = now.date()
    dob = patient.birth_date
    age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
    data = {'ahora_santiago': local_stamp(now), 'rol_consultante': membership.role.value,
            'puede_invitar': membership.is_owner and membership.role == RoleType.FAMILY,
            'ficha': {'nombre': patient.full_name, 'edad': age}}
    if patient.sex:
        data['ficha']['sexo'] = patient.sex.value
    members = await db.execute(select(User.full_name, PatientMember.role).join(
        PatientMember, PatientMember.user_id == User.id).where(PatientMember.patient_id == pid)
        .order_by(PatientMember.is_owner.desc(), User.full_name, User.id).limit(12))
    data['miembros'] = [{'nombre': name, 'rol': role.value} for name, role in members]
    plans = await db.scalars(select(Medication).where(Medication.patient_id == pid,
        Medication.discontinued_at.is_(None), or_(Medication.end_date.is_(None), Medication.end_date >= today))
        .order_by(Medication.start_date, Medication.id).limit(12))
    data['planes'] = [{'medicina': p.name, 'horarios': p.times, 'dias_lunes_cero': p.days_of_week,
                       'desde': p.start_date.isoformat(), 'hasta': p.end_date.isoformat() if p.end_date else None}
                      for p in plans]
    start = datetime.combine(today, time.min, tzinfo=SANTIAGO)
    doses = await db.scalars(select(ScheduledDose).where(ScheduledDose.patient_id == pid,
        ScheduledDose.scheduled_at >= start.astimezone(timezone.utc),
        ScheduledDose.scheduled_at < (start + timedelta(days=7)).astimezone(timezone.utc),
        ScheduledDose.status != 'cancelled').order_by(ScheduledDose.scheduled_at, ScheduledDose.id).limit(24))
    data['tomas'] = [{'medicina': d.name, 'hora': local_stamp(d.scheduled_at), 'estado': d.status} for d in doses]
    moods = {f'Hoy me siento {m}.': m for m in ('bien', 'regular', 'mal')}
    row = (await db.execute(select(CircleMessage.text, CircleMessage.created_at).where(
        CircleMessage.patient_id == pid, CircleMessage.author_role == RoleType.ELDER,
        visible('chat_message', CircleMessage.id),
        or_(*(CircleMessage.text.startswith(s) for s in moods)))
        .order_by(CircleMessage.created_at.desc(), CircleMessage.id.desc()).limit(1))).first()
    if row:
        data['animo_compartido'] = {'estado': next(m for s, m in moods.items() if row.text.lower().startswith(s.lower())),
                                   'fecha': local_stamp(row.created_at)}
    vitals = []
    for kind, unit in UNITS.items():
        v = await db.scalar(select(VitalReading).where(VitalReading.patient_id == pid, VitalReading.type == kind)
                            .order_by(VitalReading.measured_at.desc(), VitalReading.id.desc()).limit(1))
        if v:
            vitals.append({'tipo': kind, 'valor': v.value, 'unidad': unit, 'fecha': local_stamp(v.measured_at),
                           'origen': 'simulación' if v.source == 'simulator' else 'sin verificación clínica'})
    if vitals:
        data['signos'] = vitals
    return data
