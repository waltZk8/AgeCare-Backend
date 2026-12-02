# Integración con la Consola de Administración

Corresponde al contrato v1.1 (23-11-2026) y a los esquemas que publica la consola en `/api/v1/admin/openapi.json`, revisados el 01-12-2026.

## Activación

Variables del servidor. Los tokens se escriben solo en el panel de despliegue, nunca en el repositorio ni en un chat.

| Variable | Uso |
|---|---|
| `CONSOLE_INTEGRATION_ENABLED` | `true` activa envíos, lecturas y la aprobación de cuidadoras |
| `CONSOLE_BASE_URL` | Origen HTTPS de la consola, sin ruta |
| `ADMIN_INTEGRATION_TOKEN` | Token para llamar a la consola |
| `ADMIN_APP_NOTIFY_TOKEN` | Token que la consola usa para enviar avisos |
| `CONSOLE_SYNC_INTERVAL_SECONDS` | Cada cuánto se leen los feeds (300 por defecto) |

Receptor de avisos: `POST /api/v1/admin/notifications` en el dominio del servidor.

## Qué cambia al activarla

- Las familias ven solo las cuidadoras que la consola **aprobó**. Los perfiles ya publicados se envían solos y quedan en revisión hasta que alguien los apruebe.
- Los documentos legales publicados en la consola reemplazan a `TERMS_VERSION` y `TERMS_URL`.
- Los tickets, respuestas, encuestas, reportes y eventos se reenvían.
- La app muestra el contenido, los planes y los artículos publicados. Si no hay nada publicado, esas secciones no aparecen.

Sin activarla, los tickets y reportes se guardan en el servidor pero nadie de soporte los recibe, salvo por el puente con `SUPPORT_BRIDGE_KEY`.

## Avisos que recibe la app

| Tipo | Efecto |
|---|---|
| `ticket.reply` | Se agrega al ticket, aparece en Avisos y llega una notificación genérica |
| `ticket.resolved` | Habilita la encuesta, aparece en Avisos y notifica |
| `moderation.decision` con `remove` | Oculta el mensaje, la foto o el perfil; no lo borra |
| `moderation.decision` con `keep` | Lo vuelve a mostrar |

Un aviso de un ticket que la app no tiene, o de otra cuenta, responde `200` con `ignored: true` y no se aplica. La consola reintenta todo lo posterior a un aviso sin respuesta 2xx, así que rechazarlo detendría su cola.

## Ajustes antes de enviar

| Dato | Ajuste |
|---|---|
| Asunto de menos de 5 caracteres | Se antepone «Ticket: » |
| Motivo de reporte de más de 300 | Se recorta; la app guarda el completo |
| Nombres de más de 120, versión de más de 20 | Se recortan |
| Cuenta asistida sin correo | `sin-correo.<id>@agecare.example.com` |
| Perfil de cuidadora | Idiomas vacío y certificaciones verificadas 0. El puente de perfiles conserva `rating_avg=null` y `reviews_count=0`; los agregados de reseñas de K se calculan en la vitrina local |

## Límites conocidos

- Tickets, respuestas, reportes y eventos quedan guardados con su estado de envío (`pending`, `sent`, `rejected`). Si la consola está caída o responde 408, 429, 5xx, 401, 403 o una redirección, se reintentan en cada ciclo con espera creciente (de 30 segundos a una hora). Un error de validación o rechazo permanente se marca `rejected` con su código y no se reintenta. Una respuesta nunca se envía antes que su ticket. Los eventos van en lotes de hasta 500.
- Al activar la integración se enviarán también los registros anteriores que seguían pendientes; la consola ignora los duplicados por sus identificadores.
- Si la consola rechaza una respuesta por ticket cerrado (`TICKET_CLOSED`), la app conserva el texto, marca el ticket como cerrado y ofrece abrir uno nuevo.
- Las reseñas de K pueden reportarse como `review` por el mecanismo de moderación existente. Sus agregados se exponen en la API de la vitrina; el puente de perfiles conserva los valores legado indicados arriba. No se añaden envíos de creación de reseñas ni cambios de aprobación de perfiles. No existen informes premium ni director de música en la app.
- La app muestra precios; no cobra ni activa planes.

## Probar

Desde la carpeta `backend`, con `CONSOLE_BASE_URL` y `ADMIN_INTEGRATION_TOKEN` definidos en la terminal:

```
python -m scripts.probar_consola
python -m scripts.probar_consola --encuesta <ticket_id>
```

El primer comando hace los pasos 1 a 5, 8, 10, 12 y 13 de la lista de prueba. El segundo hace el paso 7, después de que la consola resuelva el ticket.
