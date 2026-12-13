"""Consultas de agenda verificables: el modelo no decide si un registro existe."""
import re
import unicodedata
from datetime import date, timedelta
from typing import NamedTuple


def normalize(value):
    return ''.join(c for c in unicodedata.normalize('NFD', value.lower()) if unicodedata.category(c) != 'Mn')


def requested_day(text, today):
    text = normalize(text)
    match = re.search(r'\b(\d{4})-(\d{2})-(\d{2})\b', text)
    if match:
        return date(*map(int, match.groups()))
    match = re.search(r'\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b', text)
    if match:
        day, month, year = map(int, match.groups())
        return date(year, month, day)
    if 'manana' in text:
        return today + timedelta(days=1)
    if 'ayer' in text:
        return today - timedelta(days=1)
    match = re.search(r'\b(?:dia|hoy|el|para)\s+(\d{1,2})\b', text)
    if match:
        return date(today.year, today.month, int(match.group(1)))
    return today


def routine_question(text):
    value = normalize(text)
    return any(word in value for word in ('rutina', 'actividad', 'agenda', 'que tengo', 'que hay para')) and not any(word in value for word in ('control', 'medicamento', 'dosis'))


MONTHS = ('enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto',
          'septiembre', 'octubre', 'noviembre', 'diciembre')


class Period(NamedTuple):
    start: date
    end: date  # exclusivo
    label: str


def _span(start, last, label):
    return Period(start, last + timedelta(days=1), label)


def requested_period(text, today):
    """Periodo nombrado en la pregunta, o None si no nombra ninguno."""
    value = normalize(text)
    match = re.search(r'\bultim[oa]s?\s+(\d{1,3})\s+(dias?|semanas?)\b', value)
    if match:
        days = int(match.group(1)) * (7 if match.group(2).startswith('semana') else 1)
        days = min(max(days, 1), 366)
        return _span(today - timedelta(days=days - 1), today, f'en los últimos {days} días')
    if re.search(r'\bsemana pasada\b', value):
        monday = today - timedelta(days=today.weekday())
        return _span(monday - timedelta(days=7), monday - timedelta(days=1), 'la semana pasada')
    if re.search(r'\bsemana\b', value):
        return _span(today - timedelta(days=6), today, 'en los últimos 7 días')
    if re.search(r'\bmes pasado\b', value):
        last = today.replace(day=1) - timedelta(days=1)
        return _span(last.replace(day=1), last, 'el mes pasado')
    if re.search(r'\beste mes\b', value):
        return _span(today.replace(day=1), today, 'este mes')
    if re.search(r'\bultimo mes\b', value):
        return _span(today - timedelta(days=29), today, 'en los últimos 30 días')
    match = re.search(r'\b(?:en|de|durante)\s+(' + '|'.join(MONTHS) + r'|setiembre)\b(?:\s+(?:de\s+|del\s+)?(\d{4}))?', value)
    if match:
        name = match.group(1).replace('setiembre', 'septiembre')
        month = MONTHS.index(name) + 1
        year = int(match.group(2)) if match.group(2) else today.year - (month > today.month)
        if 2000 <= year <= 2100:
            start = date(year, month, 1)
            following = date(year + (month == 12), month % 12 + 1, 1)
            return Period(start, following, f'en {name} de {year}')
    if re.search(r'\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/-]\d{1,2}[/-]\d{4}\b', value):
        try:
            day = requested_day(value, today)
        except ValueError:
            return None
        return _span(day, day, f'el {day:%d/%m/%Y}') if 2000 <= day.year <= 2100 else None
    if re.search(r'\bayer\b', value):
        return _span(today - timedelta(days=1), today - timedelta(days=1), 'ayer')
    if re.search(r'\bhoy\b', value):
        return _span(today, today, 'hoy')
    return None


URGENT = re.compile(r'no respira|no (me )?responde|no reacciona|inconsciente|se desmayo|desmayad|'
                    r'dolor (de|en el) pecho|convulsion|atragant|se esta ahogando|sangrando|'
                    r'se acaba de caer|se cayo y\b')
EMERGENCY_ANSWER = ('Si es una emergencia, llama ahora al 131 (ambulancia); 133 es Carabineros. '
                    'No esperes mi respuesta: AgeCare no es un servicio de emergencias.')


def emergency_question(text, today):
    return bool(URGENT.search(normalize(text))) and requested_period(text, today) is None


# Quien pide consejo no recibe un listado: responde el modelo con sus límites clínicos.
ADVICE = re.compile(r'\b(puedo|debo|deberia|le doy|le damos|darle|que hago|conviene|recomiend\w*|doble)\b')
MEDICINE = r'\b(medicin\w*|medicament\w*|remedios?|pastillas?|dosis|tomas?)\b'


def topic_of(text, period):
    """Tema que se puede responder con registros, sin consultar al modelo."""
    value = normalize(text)
    if ADVICE.search(value):
        return None
    if re.search(r'\bresum\w*\s+(?:del?\s+)?sueno\b', value):
        return 'sleep'
    if (re.search(r'\bresum\w*\s+(?:de\s+(?:los\s+)?)?signos?\b', value)
            or re.fullmatch(r'resumen (?:de hoy|de la semana)', value.strip(' ¿?!.'))):
        return 'vitals'
    sleep = re.search(r'\b(dormi\w*|duerm\w*|durmi\w*|insomnio|siestas?|sueno)\b', value)
    vital = re.search(r'\b(signos?|frecuencia cardiaca|pulso|latidos|saturacion|oxigeno|pasos)\b', value)
    if period and not (sleep or vital) and re.search(
                            r'\bresum\w*|\bcomo (estuvo|ha estado|esta|estaba|paso|le fue|anduvo|se ha sentido)\b|'
                            r'\bque tal (estuvo|paso|le fue)\b', value):
        return 'summary'
    if sleep:
        return 'sleep'
    if re.search(r'\b(saltad\w*|salto|saltaron|salta|saltando|omiti\w*|adherencia)\b', value) or (
            re.search(MEDICINE, value) and re.search(r'\b(olvid\w*|tomo|tomad\w*|tomaron)\b', value)):
        return 'adherence'
    if re.search(r'\b(que|cuales)\b.{0,40}\b(medicament\w*|medicin\w*|remedios?|pastillas?)\b', value):
        return 'medications'
    if re.search(r'\b(observacion\w*|incidentes?|relevos?|novedad\w*|bitacora|caidas?|se ha caido)\b', value):
        return 'observations'
    if re.search(r'\balertas?\b', value):
        return 'alerts'
    if re.search(r'\b(documentos?|archivos?|adjuntos?|recetas?|examen(es)?|informes?)\b', value):
        return 'documents'
    if vital:
        return 'vitals'
    return None


APP_HELP = (
    re.compile(r'\bcomo\s+(?:se\s+)?(?:invit|agreg|anad|comparto|escane|uso|usa|funciona|entro|'
               r'ingres|cambio|recuper|cierro|abro|activ|configur|vinculo|conect|encuentro|veo)'),
    re.compile(r'\bdonde\s+(?:esta|estan|veo|encuentro|aparece|puedo|se\s+ve|queda)'),
    re.compile(r'\bpara\s+que\s+(?:sirve|es)\b'),
    re.compile(r'\b(?:qr|codigo\s+(?:de\s+)?(?:invitacion|familiar|vinculacion|acceso)|invitacion|'
               r'contrasena|iniciar\s+sesion|cerrar\s+sesion|apartado|pestana|boton|menu)\b'),
)


def app_help_question(text):
    """Preguntas de uso de la aplicación: se responden sin enviar la ficha."""
    value = normalize(text)
    return any(pattern.search(value) for pattern in APP_HELP)


def records_answer(context, question):
    """None reserva la consulta para Nemotron; respuestas concretas usan registros."""
    text = normalize(question)
    routine = context['rutina_registrada']
    today = date.fromisoformat(routine['referencia'])
    if routine_question(question):
        if routine.get('restricted'):
            return 'Tu perfil no tiene acceso a la rutina de este círculo.'
        activities = routine['actividades']
        if not activities:
            return f"No hay actividades registradas para {routine['desde']} en la ficha seleccionada."
        answer = f"Actividades registradas para {routine['desde']}:\n" + '\n'.join(f"• {row['hora']} — {row['actividad']} ({row['estado']})." for row in activities)
        if routine.get('has_more'):
            answer += '\nHay más actividades. Abre Mi día o Rutina para consultarlas.'
        return answer
    if any(word in text for word in ('proximo control', 'proxima cita', 'siguiente control', 'siguiente cita')):
        future = [row for row in context['controles_registrados'] if date.fromisoformat(row['fecha']) >= today]
        if future:
            row = min(future, key=lambda r:r['fecha'])
            return f"Próximo control registrado: {row['fecha']}. {row['notas']}"
        notes = context['notas_del_perfil']
        past_dates = []
        for day, month, year in re.findall(r'\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b', notes):
            try:
                value = date(int(year), int(month), int(day))
                if value < today:
                    past_dates.append(value.isoformat())
            except ValueError:
                pass
        suffix = f" Las notas contienen fechas pasadas ({', '.join(sorted(set(past_dates)))}); deben revisarse." if past_dates else ''
        return 'No hay un próximo control futuro en los registros consultados.' + suffix
    if 'condicion' in text and not any(w in text for w in ('explica', 'significa')):
        conditions = context['condiciones_registradas']
        return 'Condiciones registradas: ' + '; '.join(conditions) if conditions else 'No hay condiciones registradas en esta ficha.'
    if any(word in text for word in ('resume', 'resumen', 'resumir')):
        lines = ['Resumen de los registros consultados:',
                 'Condiciones: ' + ('; '.join(context['condiciones_registradas']) or 'sin condiciones registradas.'),
                 'Notas del perfil: ' + (context['notas_del_perfil'] or 'sin notas registradas.')]
        future = [r for r in context['controles_registrados'] if date.fromisoformat(r['fecha']) >= today]
        if future:
            row = min(future, key=lambda r:r['fecha'])
            lines.append(f"Próximo control por fecha: {row['fecha']}. {row['notas']}")
        elif context['controles_registrados']:
            row = max(context['controles_registrados'], key=lambda r:r['fecha'])
            lines.append(f"Último control registrado: {row['fecha']}. No es una cita futura.")
        if routine['actividades']:
            lines.append('Rutina consultada:\n' + '\n'.join(f"• {r['fecha']} {r['hora']} — {r['actividad']} ({r['estado']})." for r in routine['actividades']))
        return '\n'.join(lines)
    return None
