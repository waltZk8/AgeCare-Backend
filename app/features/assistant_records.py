"""Consultas de agenda verificables: el modelo no decide si un registro existe."""
import re
import unicodedata
from datetime import date, timedelta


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
