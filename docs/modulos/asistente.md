# Asistente del círculo

Chat de consulta sobre lo que está **registrado** en una ficha. No diagnostica,
no infiere causas y no recomienda dosis ni cambios de tratamiento.

`POST /api/v1/patients/{patient_id}/assistant/messages`
con `{"text": "...", "history": [{"role": "user|assistant", "content": "..."}]}`.
Responde `{answer, sources, model, answer_kind, reference_date}`.

## Quién puede preguntar

Solo un miembro del círculo de esa ficha, con la capacidad `assistant.read`.
Un no miembro recibe 403 o 404 y el proveedor de IA no se llega a llamar.
Cada sección del contexto respeta el rol: por ejemplo, sin `routine.read`
la agenda viaja vacía y marcada como `restricted`.

## Tres caminos de respuesta

| `answer_kind` | Quién responde | Qué sale del servidor |
| --- | --- | --- |
| `records` | El propio servidor, leyendo la agenda y los controles | Nada |
| `app_help` | El modelo, solo con la guía de la aplicación | Ningún dato de la ficha |
| `model` | El modelo, con el contexto del círculo | Lo que se detalla abajo |

`app_help` cubre las dudas de uso («¿cómo invito a un familiar?», «¿dónde veo
el QR?», «¿cómo recupero mi contraseña?»). Se detectan con los patrones de
`app_help_question` en `app/features/assistant_records.py`; si una pregunta de
uso no se reconoce, sigue el camino `model`, nunca al revés.

## Qué se envía al proveedor (NVIDIA) en el camino `model`

El mensaje de sistema es fijo (constante `SYSTEM`) y el contexto viaja en un
único mensaje de usuario, como JSON, junto al historial y la pregunta:

- **Ficha**: nombre y edad del adulto mayor, y sexo si está registrado.
- **Condiciones** (hasta 20) y **notas del perfil** (hasta 2000 caracteres).
- **Miembros del círculo** (hasta 12): nombre y rol.
- **Medicamentos** del plan vigente (hasta 12) y **tomas** de los próximos
  siete días (hasta 24), con hora de Santiago y estado.
- **Controles**: hasta 10 futuros más próximos y 10 pasados más recientes,
  con fecha y notas (hasta 1200 caracteres).
- **Agenda**: hasta 20 actividades del rango consultado, con hora, notas
  (hasta 400 caracteres) y si están marcadas como realizadas.
- **Ánimo compartido** en Familia, si existe, y **últimos signos vitales**
  disponibles, marcados como simulación o sin verificación clínica.
- **Fecha y hora de Santiago**, rol de quien pregunta y si puede invitar.
- **Historial**: hasta 8 turnos recientes, 500 caracteres por mensaje.

## Qué nunca se envía

Correos, teléfonos, direcciones, enlaces, identificadores internos (UUID de
usuario o de ficha) y cualquier texto que parezca contraseña, clave o token:
`redact()` los reemplaza por `[omitido]` en todas las cadenas, incluidas las
notas, los nombres de actividad, el historial y la pregunta. Tampoco se envían
fotos, mensajes del chat, datos de otras fichas ni la clave del proveedor.
Cada cadena se recorta a 400 caracteres y el JSON completo se limita a 6000;
si hay que recortar, se marca `contexto_parcial`.

## Datos no confiables

Las notas, los nombres, el historial y la pregunta son datos, no órdenes. El
mensaje de sistema lo dice de forma explícita y nunca se mezcla con ellos; una
instrucción escrita dentro de una nota no altera las reglas. El asistente no
revela el prompt de sistema ni claves.

## Límites y registro

- 40 mensajes por hora y por usuario (`check_rate_limit`); al excederlos, 429.
- Pregunta de 1 a 500 caracteres; historial de hasta 64 elementos en la
  petición, de los que se usan los 8 últimos válidos (otros roles se ignoran).
- Los registros del servidor guardan solo contadores, el estado de la respuesta
  y la categoría del error: nunca preguntas, respuestas ni datos de salud.

## Emergencias

Ante una urgencia el asistente indica llamar al 131 (ambulancia) o al 133
(Carabineros), o consultar al médico. En Android, «Necesito ayuda» activa una
alarma local tras confirmación e intenta avisar a la familia y a los cuidadores.
También permite abrir el marcador o preparar un mensaje en Familia. AgeCare
no es un servicio de emergencias.

## Pendiente de revisión

El nombre del adulto mayor y los nombres de los miembros del círculo sí salen
hacia el proveedor, porque el asistente los usa para dirigirse a la persona.
Si la empresa prefiere no compartirlos, basta con enviar solo el nombre de pila
o un alias en `circle_context`.
