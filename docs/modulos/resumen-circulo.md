# Tu círculo hoy

`GET /api/v1/patients/{patient_id}/overview` devuelve los hechos registrados para una ficha activa. Requiere sesión Bearer y membresía del círculo. Una petición sin sesión recibe 401. Una ficha inexistente, archivada o ajena recibe el mismo 403.

| Campo | Contenido |
| --- | --- |
| `date` | Día de la consulta en America/Santiago, en formato AAAA-MM-DD. |
| `agenda_available` | Permiso de lectura de rutina. Es verdadero incluso si la agenda está vacía. El rol médico recibe falso. |
| `activities`, `more_activities` | Hasta cinco actividades de hoy sin completar, con `activity_time` (HH:MM) y `title`. El indicador es verdadero si hay una sexta. |
| `doses`, `more_doses` | Hasta cinco tomas de hoy ya programadas con estado `pending`. Cada una contiene `time` (HH:MM), `name` y `dose` de la toma registrada. El indicador es verdadero si hay una sexta. |
| `next_control` | Objeto con `date` y `notes` del control más cercano desde hoy inclusive, o `null`. Los controles tienen fecha sin hora. |
| `scope` | Texto informativo que recuerda el alcance del resumen e identifica las secciones cuya lectura falló. |

Las listas se ordenan por hora, con desempate por identificador. Las lecturas vacías devuelven listas vacías. El endpoint consulta la programación existente sin generar tomas ni calcular dosis. La respuesta lleva `Cache-Control: private, no-store`. El limitador compartido del proyecto admite 60 solicitudes por minuto por IP para esta ruta en cada proceso.

Ante un error recuperable de base de datos en una sección, su lectura se revierte por separado. La respuesta conserva las demás secciones y advierte en `scope` cuáles quedaron sin verificar. Si fallan todas las secciones aplicables por esta causa, responde 503. Los eventos de degradación identifican solo la sección.
