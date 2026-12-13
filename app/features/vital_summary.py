"""Presentación local de los agregados de Monitoreo, sin consultar al modelo."""
from collections import Counter
from statistics import fmean

from app.features import assistant_context as data
from app.features.spike_client import SLEEP_KIND

SIGN_NAMES = {'heart_rate': ('Pulso', 'lpm'), 'spo2': ('Saturación de oxígeno', '%'), 'steps': ('Pasos', 'pasos')}
SLEEP_NOTE = 'Referencia orientativa desde los 65 años. No es un diagnóstico.'
SLEEP_LABELS = ('buen descanso', 'descanso regular', 'poco descanso', 'más de lo habitual')


def sleep_label(minutes):
    if minutes < 360:
        return SLEEP_LABELS[2]
    if minutes < 420:
        return SLEEP_LABELS[1]
    if minutes <= 540:
        return SLEEP_LABELS[0]
    return SLEEP_LABELS[3]


def number(value):
    return str(int(value)) if value == int(value) else f'{value:.1f}'.replace('.', ',')


def duration(minutes):
    hours, mins = divmod(int(minutes + 0.5), 60)
    if not hours:
        return f'{mins} min'
    return f'{hours} h {mins} min' if mins else f'{hours} h'


def nightly_sleep(row, elder):
    value = row['value']
    line = f"{'Dormiste' if elder else 'Sueño:'} {duration(value)} ({sleep_label(value)})"
    labels = {'deep': 'profundo', 'light': 'ligero', 'rem': 'REM', 'awake': 'despierto'}
    stages = row.get('sleep_stages') or {}
    parts = [f'{name} {duration(stages[stage])}' for stage, name in labels.items() if stage in stages]
    return line + ('. Fases: ' + ', '.join(parts) if parts else '') + '.'


def sleep_line(days, elder):
    recorded = [day for day in days if day['total'] is not None]
    if not recorded:
        return 'No hay registros de sueño. Se muestran cuando llegan lecturas de un reloj autorizado.'
    if len(days) == 1:
        return nightly_sleep(recorded[0]['latest'], elder)
    minutes = [day['total'] for day in recorded]
    counts = Counter(map(sleep_label, minutes))
    breakdown = ', '.join(
        f'{counts[label]} {name}' for label, name in zip(
            SLEEP_LABELS, ('de buen descanso', 'regular', 'de poco descanso', 'de más de lo habitual'), strict=True)
        if counts[label]
    )
    subject = 'Tienes' if elder else 'Sueño:'
    nights = 'noche con datos' if len(minutes) == 1 else 'noches con datos'
    return (f'{subject} {len(minutes)} {nights}, promedio {duration(fmean(minutes))}, '
            f'entre {duration(min(minutes))} y {duration(max(minutes))}. Noches: {breakdown}.')


def measurement_line(kind, days, threshold, elder):
    name, unit = SIGN_NAMES[kind]
    totals = kind == 'steps'
    recorded = [day for day in days if day['count']]
    if not recorded:
        return f'{name}: sin datos' + (' completos.' if any(not day['complete'] for day in days) else '.')
    simulation = ' (incluye simulación)' if any(day['has_simulated'] for day in recorded) else ''
    last = recorded[-1]['latest']
    if len(days) == 1 and totals:
        figure = f"{'Diste ' if elder else ''}{number(recorded[0]['total'])} pasos"
    elif len(days) == 1 and elder:
        figure = f"tu última lectura fue {number(last['value'])} {unit}"
    else:
        if totals:
            values = [day['total'] for day in recorded]
            low, high, average = min(values), max(values), fmean(values)
        else:
            low = min(day['min'] for day in recorded)
            high = max(day['max'] for day in recorded)
            average = sum(day['average'] * day['count'] for day in recorded) / sum(day['count'] for day in recorded)
        figure = f'entre {number(low)} y {number(high)} {unit}, promedio {number(average)} {unit}'
        if totals:
            figure += ' por día con datos'
        if len(days) > 1:
            figure += f' ({len(recorded)} de {len(days)} días con datos)'
    if threshold and len(days) == 1:
        minimum, maximum = threshold['min'], threshold['max']
        status = 'En rango' if minimum <= last['value'] <= maximum else 'Fuera de rango'
        figure += f'. {status} ({number(minimum)}–{number(maximum)} {unit}) en la última lectura'
    return f'{name}{simulation}: {figure}.'


def clinical_warning(elder):
    if elder:
        return 'Tus registros no tienen validación clínica. Si tienes dudas, consulta a tu médico.'
    return 'Son registros sin validación clínica. Ante dudas, consulta al médico.'


def sign_lines(signs, *, elder, sleep_only=False):
    lines, refs = [], []
    for kind in ('heart_rate', 'spo2', 'sleep', 'steps'):
        if sleep_only and kind != 'sleep':
            continue
        sign = signs[kind]
        days = sign['days']
        if kind == 'sleep':
            name = 'Sueño'
            lines.append(sleep_line(days, elder))
        else:
            name = SIGN_NAMES[kind][0]
            lines.append(measurement_line(kind, days, sign['threshold'], elder))
        row = next((day['latest'] for day in reversed(days) if day['latest']), None)
        if row:
            refs.append(data.ref('vital', row['reading_id'], name))
    if not sleep_only:
        lines.append(clinical_warning(elder))
    if any(day['total'] is not None for day in signs['sleep']['days']):
        lines.append(SLEEP_NOTE)
    return lines, refs


def referenced_vital(row, elder):
    if row['type'] == SLEEP_KIND:
        return f'{nightly_sleep(row, elder)} {SLEEP_NOTE}'
    name, unit = SIGN_NAMES[row['type']]
    source = {'simulator': 'simulación', 'manual': 'entrada manual', 'wearable': 'reloj'}.get(row['source'])
    figure = f"{number(row['value'])} {unit}, el {data.local(row['measured_at']):%d/%m a las %H:%M}"
    return f"{name}: {'tu lectura fue ' if elder else ''}{figure} ({source}). {clinical_warning(elder)}"
