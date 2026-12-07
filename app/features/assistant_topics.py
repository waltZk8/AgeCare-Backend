"""Respuestas calculadas con los registros de la ficha: no consultan al modelo."""
from datetime import timedelta

from app.features import assistant_context as data
from app.features.assistant_records import Period, normalize
from app.features.vitals import UNITS

DEFAULT_DAYS = {'adherence': 7, 'vitals': 7, 'sleep': 7, 'observations': 30, 'alerts': 30, 'documents': 30}
VITAL_NAMES = {'heart_rate': 'Frecuencia cardíaca', 'spo2': 'Saturación de oxígeno', 'steps': 'Pasos'}
MOOD_ORDER = ('bien', 'regular', 'mal')
AREA_NAMES = {'observations': 'las observaciones', 'alerts': 'las alertas', 'documents': 'los documentos'}
SHOWN = 15


def default_period(topic, today):
    days = DEFAULT_DAYS.get(topic, 7)
    return Period(today - timedelta(days=days - 1), today + timedelta(days=1), f'en los últimos {days} días')


def _result(text, references=(), sources=()):
    return {'answer': text, 'references': list(references)[:20], 'sources': list(sources)}


def _span_source(name, period):
    return f'{name} del {period.start:%d/%m/%Y} al {period.end - timedelta(days=1):%d/%m/%Y}'


def _listing(lines, where):
    more = len(lines) - SHOWN
    return lines[:SHOWN] + ([f'Hay {more} más en {where}.'] if more > 0 else [])


def _past(rows, now):
    return [d for d in rows if data.utc_value(d.scheduled_at) <= now]


def _dose_counts(rows):
    return tuple(sum(1 for d in rows if d.status == status) for status in ('taken', 'omitted', 'pending'))


async def adherence(db, patient, allowed, period, now, question):
    rows = _past(await data.doses(db, patient.id, period.start, period.end), now)
    if not rows:
        return _result(f'No hay tomas programadas {period.label} en esta ficha.',
                       sources=[_span_source('Registro de tomas', period)])
    taken, omitted, pending = _dose_counts(rows)
    lines = [f'Tomas {period.label}: {taken} marcadas como tomadas, {omitted} como omitidas y {pending} sin registro.']
    open_rows = [d for d in rows if d.status != 'taken']
    lines += _listing([
        f'• {data.local(d.scheduled_at):%d/%m %H:%M}: {d.name} {d.dose}, '
        + ('omitida' + (f' ({d.reason})' if d.reason else '') if d.status == 'omitted' else 'sin registro')
        for d in open_rows], 'Medicamentos')
    if pending:
        lines.append('«Sin registro» significa que nadie la marcó; no confirma que no se haya tomado.')
    return _result('\n'.join(lines),
                   [data.ref('medication', d.id, f'{d.name}, {data.local(d.scheduled_at):%d/%m %H:%M}') for d in open_rows or rows],
                   [_span_source('Registro de tomas', period)])


async def medications(db, patient, allowed, period, now, question):
    if period.label == 'hoy':
        today_rows = await data.doses(db, patient.id, period.start, period.end)
        if today_rows:
            states = {'taken': 'tomada', 'omitted': 'omitida'}
            lines = ['Tomas programadas para hoy:'] + _listing([
                f'• {data.local(d.scheduled_at):%H:%M}: {d.name} {d.dose}, {states.get(d.status, "sin registro")}.'
                for d in today_rows], 'Medicamentos')
            return _result('\n'.join(lines),
                           [data.ref('medication', d.id, f'{d.name}, {data.local(d.scheduled_at):%H:%M}') for d in today_rows],
                           ['Tomas de hoy'])
    plans = await data.active_plans(db, patient.id, now.date())
    if not plans:
        return _result('No hay medicamentos vigentes registrados en esta ficha.', sources=['Plan de medicamentos'])
    lines = ['Medicamentos vigentes registrados:']
    for plan in plans:
        days = '' if len(plan.days_of_week) == 7 else ', no todos los días'
        lines.append(f'• {plan.name} {plan.dose}: {", ".join(plan.times)}{days}.'
                     + (f' {plan.instructions}' if plan.instructions else ''))
    return _result('\n'.join(lines), [data.ref('medication', p.id, f'Plan de {p.name}') for p in plans],
                   ['Plan de medicamentos'])


SLEEP_WORDS = ('dorm', 'duerm', 'durm', 'sueno', 'insomnio', 'siesta')


async def sleep(db, patient, allowed, period, now, question):
    found, references = [], []
    for note in await data.observations(db, patient.id, allowed, period.start, period.end, 100):
        if any(word in normalize(note.body) for word in SLEEP_WORDS):
            found.append(f'• {data.local(note.occurred_at):%d/%m}: {note.body[:300]}')
            references.append(data.ref('observation', note.id, data.observation_label(note)))
    for row in await data.controls(db, patient.id, allowed, period.start, period.end, 100):
        if any(word in normalize(row.notes) for word in SLEEP_WORDS):
            found.append(f'• {row.control_date:%d/%m}: {row.notes[:300]}')
            references.append(data.ref('document', row.id, f'Registro del {row.control_date:%d/%m}'))
    text = 'AgeCare no registra mediciones de sueño: todavía no hay un dispositivo que lo mida.'
    if found:
        text += f'\nEn las anotaciones {period.label} se menciona:\n' + '\n'.join(_listing(found, 'la ficha'))
    else:
        text += f' Tampoco encontré anotaciones sobre el sueño {period.label}.'
    return _result(text, references, [_span_source('Anotaciones de la ficha', period)])


async def observations(db, patient, allowed, period, now, question):
    notes = await data.observations(db, patient.id, allowed, period.start, period.end)
    sources = [_span_source('Incidentes y relevos', period)]
    if not notes:
        return _result(f'No hay incidentes ni notas de relevo {period.label}.', sources=sources)
    lines = [f'Incidentes y relevos {period.label}:'] + _listing([
        f'• {data.local(n.occurred_at):%d/%m %H:%M}, '
        + (f'incidente ({n.incident_type})' if n.kind == 'incident' else 'relevo') + f': {n.body[:300]}'
        for n in notes], 'Incidentes y relevo')
    return _result('\n'.join(lines),
                   [data.ref('observation', n.id, data.observation_label(n)) for n in notes], sources)


async def alerts(db, patient, allowed, period, now, question):
    found = await data.alerts(db, patient.id, allowed, period.start, period.end)
    sources = [_span_source('Alertas del círculo', period)]
    if not found:
        return _result(f'No hay alertas registradas {period.label}.', sources=sources)
    lines = [f'Alertas {period.label}:'] + _listing([
        f'• {data.alert_label(a, d)}: ' + ('atendida.' if a.attended_at else 'sin atender.')
        for a, d in found], 'Alertas')
    return _result('\n'.join(lines),
                   [data.ref('alert', a.id, data.alert_label(a, d)) for a, d in found], sources)


def _vital_lines(readings):
    lines, references = [], []
    for kind, unit in UNITS.items():
        rows = [r for r in readings if r.type == kind]
        if not rows:
            continue
        values = [r.value for r in rows]
        simulated = ' (simulación)' if all(r.source == 'simulator' for r in rows) else ''
        figure = (f'máximo {max(values):g} {unit}' if kind == 'steps' else
                  f'entre {min(values):g} y {max(values):g} {unit}, promedio {sum(values) / len(values):.0f}')
        lines.append(f'• {VITAL_NAMES[kind]}{simulated}: {figure} ({len(rows)} lecturas).')
        references.append(data.ref('vital', rows[0].id, f'{VITAL_NAMES[kind]} del {data.local(rows[0].measured_at):%d/%m}'))
    return lines, references


async def vitals(db, patient, allowed, period, now, question):
    lines, references = _vital_lines(await data.vital_readings(db, patient.id, period.start, period.end))
    sources = [_span_source('Signos registrados', period)]
    if not lines:
        return _result(f'No hay signos registrados {period.label}.', sources=sources)
    return _result('\n'.join([f'Signos {period.label}:'] + lines
                             + ['Son registros sin validación clínica. Ante dudas, consulta al médico.']),
                   references, sources)


async def documents(db, patient, allowed, period, now, question):
    files = await data.documents(db, patient.id, allowed, period.start, period.end)
    sources = [_span_source('Documentos de controles', period)]
    if not files:
        return _result(f'No hay documentos adjuntos {period.label}.', sources=sources)
    lines = [f'Documentos {period.label}:'] + _listing(
        [f'• {day:%d/%m/%Y}: {name}' for _, name, day in files], 'Controles')
    lines.append('No leo el contenido de los archivos; ábrelos en Controles.')
    return _result('\n'.join(lines),
                   [data.ref('document', identifier, name) for identifier, name, _ in files], sources)


async def summary(db, patient, allowed, period, now, question):
    pid, start, end = patient.id, period.start, period.end
    lines, references = [], []
    rows = _past(await data.doses(db, pid, start, end), now)
    if rows:
        taken, omitted, pending = _dose_counts(rows)
        lines.append(f'Medicamentos: {taken} tomas marcadas, {omitted} omitidas y {pending} sin registro.')
        references += [data.ref('medication', d.id, f'{d.name}, {data.local(d.scheduled_at):%d/%m %H:%M}')
                       for d in rows if d.status == 'omitted'][:5]
    mood_rows = await data.moods(db, pid, allowed, start, end)
    if mood_rows:
        lines.append('Ánimo compartido: ' + ', '.join(
            f'{name} {sum(1 for mood, _ in mood_rows if mood == name)}' for name in MOOD_ORDER) + ' (veces).')
    vital_lines, vital_refs = _vital_lines(await data.vital_readings(db, pid, start, end))
    if vital_lines:
        lines += ['Signos:'] + vital_lines
        references += vital_refs
    records = await data.controls(db, pid, allowed, start, end)
    if records:
        lines.append('Controles y registros:')
        lines += [f'• {r.control_date:%d/%m}: {r.notes[:200]}' for r in records[:5]]
        references += [data.ref('document', r.id, f'Registro del {r.control_date:%d/%m}') for r in records[:5]]
    notes = await data.observations(db, pid, allowed, start, end)
    if notes:
        lines.append(f'Incidentes y relevos: {len(notes)}.')
        lines += [f'• {data.local(n.occurred_at):%d/%m}: {n.body[:200]}' for n in notes[:5]]
        references += [data.ref('observation', n.id, data.observation_label(n)) for n in notes[:5]]
    found = await data.alerts(db, pid, allowed, start, end)
    if found:
        open_count = sum(1 for a, _ in found if a.attended_at is None)
        lines.append(f'Alertas: {len(found)}, {open_count} sin atender.')
        references += [data.ref('alert', a.id, data.alert_label(a, d)) for a, d in found[:5]]
    planned = [a for a in await data.activities(db, pid, allowed, start, end) if data.utc_value(a.scheduled_at) <= now]
    if planned:
        lines.append(f'Rutina: {sum(1 for a in planned if a.completed_at)} de {len(planned)} actividades marcadas como hechas.')
    files = await data.documents(db, pid, allowed, start, end)
    if files:
        lines.append(f'Documentos adjuntos: {len(files)}.')
        references += [data.ref('document', identifier, name) for identifier, name, _ in files[:3]]
    sources = [_span_source('Registros de la ficha', period)]
    if not lines:
        return _result(f'No hay registros {period.label} en esta ficha.', sources=sources)
    return _result('\n'.join([f'Resumen {period.label}, según lo registrado:'] + lines), references, sources)


HANDLERS = {'adherence': adherence, 'medications': medications, 'sleep': sleep, 'observations': observations,
            'alerts': alerts, 'vitals': vitals, 'documents': documents, 'summary': summary}


async def answer_topic(topic, db, patient, allowed, period, now, question):
    if topic in AREA_NAMES and not data.can(allowed, topic):
        return {**_result(f'Tu perfil no tiene acceso a {AREA_NAMES[topic]} de este círculo.'), 'restricted': True}
    period = period or default_period(topic, now.date())
    return await HANDLERS[topic](db, patient, allowed, period, now, question)
