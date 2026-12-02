# Reseñas de cuidadoras — entrega K

Las reseñas son opiniones de cuentas de AgeCare. No acreditan una contratación, un pago ni verificación profesional. Se mantienen las políticas de acceso de la vitrina: familia consulta perfiles publicados visibles; cuidadora consulta sus propias reseñas; médico y adulto mayor no acceden a este apartado. La familia es el rol autor de reseñas de esta vitrina.

## Elegibilidad y autoría

Para crear una reseña, la cuenta familiar debe tener correo confirmado y cumplir **al menos una** condición comprobada por el servidor:

- Existe una consulta `CareInquiry` de esa cuenta con la cuidadora. Su existencia prueba contacto dentro de la app, no prestación de un servicio. No se exige contratación ni consulta aceptada.
- Ambas cuentas pertenecen a un mismo círculo activo. Compartir círculos distintos con cuidadoras distintas no califica; un círculo archivado no califica por sí solo.

El perfil debe seguir publicado, visible y con el criterio vigente de aprobación de consola cuando la integración está habilitada. Un reporte de reseña no vuelve visible un perfil oculto. La cuidadora puede consultar y reportar comentarios de su propio perfil, incluso desde su apartado de perfil, pero no crear autorreseñas, editar ni borrar reseñas.

El autor se obtiene de la sesión; el payload no admite autor ni círculo aportados por el cliente. La respuesta pública no contiene autor UUID, nombre real, correo, paciente ni círculo. Solo indica «Integrante de AgeCare» y si la reseña es de la cuenta actual. Las FK conservan atribución interna; esta entrega no incorpora un flujo de eliminación de cuentas o de reseñas.

## API

Prefijo predeterminado `/api/v1`:

- `GET /marketplace/caregivers/{id}/reviews?page=1`: 20 reseñas visibles por página; orden por creación e ID descendentes. Devuelve `items`, `has_more`, `review_count`, `rating_average`, `can_review` y `already_reviewed`. Una reseña propia oculta sigue bloqueando la creación de otra, sin exponer su cuerpo en el listado.
- `POST /marketplace/caregivers/{id}/reviews`: `{"stars":4,"comment":"Opinión breve"}`. Estrellas enteras estrictas 1–5; comentario de 1–500 caracteres, retirando espacios exteriores y rechazando el carácter NUL. Los campos adicionales se rechazan. Respuesta 201 con ID, estrellas, comentario, fecha y atribución pública mínima.

Una pareja autor/cuidadora tiene una sola fila. Reintentar el mismo contenido devuelve esa fila; contenido distinto responde 409 y no reemplaza el registro. Se serializa por autor en PostgreSQL y se usa además `ON CONFLICT DO NOTHING` con restricción única como protección de inserción. No hay rutas PUT, PATCH o DELETE para las reseñas. Las respuestas de datos están marcadas `private, no-store` por la dependencia de la vitrina.

El listado de cuidadoras existente agrega `review_count` y `rating_average`. Se calculan con una consulta agrupada para los perfiles de la página, sin una consulta extra por tarjeta. Solo cuentan reseñas no ocultas por moderación. Con cero reseñas: cantidad 0 y promedio nulo, mostrado como «Sin reseñas». El promedio se redondea a dos decimales; no es un indicador clínico ni una calificación avalada por AgeCare.

## Moderación existente

`POST /moderation/reports` acepta `content_type=review` y el UUID de la reseña. Comprueba visibilidad y captura comentario/estrellas con la identidad interna de autor/reporter exigida por el contrato vigente de reportes. Reutiliza `ContentReport`, `console_delivery` y el tipo canónico `review`; no hay otra cola ni job. `moderation.decision` de la consola oculta/restaura mediante `ModerationRemoval`, sin borrar la reseña. La decisión afecta inmediatamente al detalle y a los agregados que se consulten después.

El comentario es texto público aportado por su autor. La interfaz advierte que no se incluyan nombres de pacientes, diagnósticos ni datos de contacto y ofrece «Reportar»; no se afirma una detección automática de información sensible. El servidor no añade información del círculo ni del paciente al comentario, al listado o a la captura de moderación.

El puente de perfiles de consola conserva sus campos legado `rating_avg=null` y `reviews_count=0`; los agregados nuevos pertenecen a la vitrina local. No se introducen reenvíos de perfiles por cada reseña ni se alteran aprobaciones. La interoperabilidad real con la consola sigue requiriendo verificación conjunta; esta entrega solo usa dobles locales.

## Flutter y fallos de red

Desde Inicio → «Cuidadoras y cuidadores», cada tarjeta muestra promedio/cantidad; el detalle abre «Ver reseñas». El perfil de cuidadora ofrece «Ver mis reseñas». La selección de estrellas es explícita, sin preseleccionar una valoración positiva. Se conserva texto y estrellas ante un envío incierto y se reintenta el mismo payload. El recibo de guardado bloquea una segunda reseña aunque falle la recarga posterior; hasta actualizar los datos se indica que la calificación está pendiente de actualizar. Un 503 conserva las filas; un 401/403/404 confirmado retira las filas inaccesibles.

Atrás confirma antes de descartar un borrador y la entrada directa tiene regreso a la vitrina. Al volver de reseñas se actualiza la vitrina para reflejar los agregados actuales. Los comentarios reutilizan `ReportAction(contentType: 'review')`.

## Migración y alcance de QA

`caregiver_reviews_20261211` sigue a `daily_wellbeing_20261210`. Añade la tabla e índices y amplía el CHECK existente de reportes a `review`, sin eliminar filas anteriores. La bajada se rechaza si perdería reseñas o reportes de reseñas. Las pruebas ejecutan subida/bajada SQLite y generan SQL PostgreSQL; generar SQL no acredita haberlo ejecutado en PostgreSQL real. Resultados, comandos y límites: `codigo/INFORME_ENTREGA_K.md`.
