# Fotos del círculo y bitácora clínica

**Estado:** publicado mediante Backend #7 y Frontend #4. La verificación descrita conserva la fecha y alcance del incremento. [Índice](../README.md) · [Estado y evidencia](../estado-y-evidencia.md).

Incremento del 15 de octubre de 2026. Walter eligió registrar controles con fecha y notas, sin archivos. Las fotos familiares sí se cargan y se comparten entre cuentas autorizadas.

El diagnóstico y la verificación local del 24 de noviembre se encuentran en el [informe F1 de fotos y urgencias](f1-fotos-colores.md).

## Actualización local D1 (1 de diciembre de 2026)

El incremento D1 no está publicado. Agrega categorías persistentes `general` y `clinical`, con migración `photo_categories_20261204` posterior a `help_response_20261203`. Todas las fotos previas quedan generales sin cambiar sus bytes. La reversión conserva las imágenes y elimina clasificación y vínculo; por ello debe revisarse antes de volver a una versión sin categorías.

Comunicación muestra Recuerdos; Salud muestra Fotografías clínicas. La app requiere la marca `photo_categories` y clasificación explícita para mostrar imágenes como clínicas. Un servidor anterior mantiene la galería general y no habilita la clínica.

## Contratos

- GET/POST `/api/v1/patients/{patient_id}/controls`: fechas y notas; listado paginado de 20 y máximo 200 registros por círculo. El contrato D2 se detalla a continuación; sin `journal=true` solo se listan controles.
- PATCH `/controls/{control_id}`: fecha, notas y versión. Una edición obsoleta responde 409, sin sobrescribir la edición ajena.
- DELETE `/controls/{control_id}?version=N`: eliminación con comprobación de versión.
- GET `/photos?category=general|clinical`: metadatos de hasta 20 fotos de esa categoría, sin binarios. Sin parámetro devuelve generales, compatible con APK antiguas. La respuesta anuncia `photo_categories: true` y devuelve `category`, `control_id` y permisos de cada foto.
- POST `/photos`: JSON con `caption` e `image_base64` de imagen raster; `category` es opcional y por defecto `general`. Solo una clínica admite `control_id` opcional, validado contra un control del mismo círculo. Borrar el control deja el vínculo nulo y conserva la imagen. El cuerpo se lee con un límite de 3 MiB; imagen original decodificada hasta 2 MiB y 12 megapíxeles. No admite SVG, GIF ni imágenes animadas.
- GET `/photos/{photo_id}`: JPEG en base64 únicamente para un integrante autenticado del paciente correspondiente; no hay URL pública. Cache-Control private, no-store.
- DELETE `/photos/{photo_id}`: familiar autor o familiar responsable; el médico solo elimina sus propias clínicas. Cuidador y adulto mayor conservan su restricción de borrado.

## Permisos

| Operación | Familia | Cuidador | Médico | Adulto mayor | Cuenta ajena |
|---|---|---|---|---|---|
| Ver controles del círculo | Sí | Sí | Sí | Sí | No |
| Ver recuerdos generales | Sí | Sí | No | Sí | No |
| Ver fotografías clínicas | Sí | Sí | Sí | Sí | No |
| Crear registro | Sí | Sí | Sí | No | No |
| Editar registro / modificar sus adjuntos | Solo propio | Solo propio | Solo propio | No | No |
| Eliminar registro y todos sus adjuntos | Autor o responsable | Solo propio | Solo propio | No | No |
| Publicar foto familiar | Sí | Sí | No | No | No |
| Publicar foto clínica | Sí | Sí | Sí | No | No |
| Eliminar foto | Autor o responsable | No | Solo clínica propia | No | No |

La autorización se valida contra la membresía, no contra el perfil elegido al registrarse. Un control es una fecha con notas; no crea una prescripción ni una tarea de administración de medicamentos. Sus cambios invalidan la agenda de recordatorios y notifican a los miembros autorizados según los flujos vigentes. Exámenes, indicaciones y notas no entran en la agenda ni generan recordatorios.

## Actualización local D2 (1 de diciembre de 2026, sin publicar)

`GET /controls?journal=true&kind=exam&page=1` habilita la bitácora completa, ordenada por fecha, creación e identificador descendentes, con filtro opcional `control|exam|instruction|note`. La respuesta anuncia `clinical_log: true`. Sin `journal` se conserva la vista de controles de APK anteriores. Crear sin `kind` sigue creando un control; editar sin `kind` conserva el tipo existente. Cada fila informa autor (o «Sin autor»), editor, fecha de edición y permisos de la cuenta. Los conflictos de versión responden 409.

`GET/POST /controls/{control_id}/attachments` lista o agrega archivos. POST recibe cuerpo binario, `filename`, `client_id` UUID y `version` como parámetros; repetir la misma solicitud no duplica el archivo. `GET/DELETE /attachments/{attachment_id}` descarga o elimina; DELETE requiere `version`. Cada acceso comprueba membresía y círculo; las lecturas aplican también `moderation_removals.visible`. Solo el autor modifica adjuntos. El familiar responsable puede eliminar el registro completo con sus archivos.

Se admiten JPEG, PNG y WebP recodificados como JPEG, PDF estructuralmente válido sin cifrar y DOCX sin macros. No se admiten DOC, tipos falsos, ZIP cifrados o anómalos. Límites: 5 archivos por registro, 5 MiB de entrada por archivo, 50 MiB guardados por círculo y 150 MiB globales para adjuntos (cuotas independientes de la galería). La misma fila global de bloqueo serializa las comprobaciones en PostgreSQL. Los documentos se validan sin renderizarlos ni convertirlos; ZIP tiene límites de entradas, expansión y proporción, y el análisis PDF limita recursos. No hay antivirus. Descargar exige sesión y devuelve `private, no-store`, `attachment` y `nosniff`.

En la app: Salud → bitácora → Adjuntos. El selector y el visor usan `file_picker` 10.3.10 y `open_filex` 5.0.0. Antes de abrir documentos se advierte la ausencia de antivirus; cada apertura vuelve a descargar con autorización. Solo se entrega al visor una copia de la caché privada, invalidada y eliminada al salir del círculo, perder acceso o cerrar sesión. Una aplicación externa puede conservar su propia copia: AgeCare no puede revocarla. La app informa si no hay visor instalado. El manifiesto elimina las cuatro declaraciones READ de almacenamiento/medios aportadas por dependencias y conserva cámara y micrófono.

La migración `clinical_log_20261205` sigue a `photo_categories_20261204`, preserva controles existentes y permite autor nulo. Su reversión se detiene si hay adjuntos, tipos distintos de control o registros sin autor: primero se deben respaldar y resolver esos datos; no los elimina silenciosamente. No modifica las columnas protegidas de `users` ni las migraciones de consola.

## Almacenamiento y límites

Para este piloto de presupuesto adicional cero se guardan JPEG reducidos en PostgreSQL, fuera del disco efímero de Render. Pillow 12.3.0 valida la imagen, aplica orientación, limita a 1200×1200, convierte a RGB y vuelve a codificar sin metadatos originales. Máximo 512 KiB guardados por foto, 20 generales y 20 clínicas por círculo, manteniendo 200 fotos globales (hasta 100 MiB de binarios). La fila `photo_storage_lock` serializa la comprobación de cuota en PostgreSQL. Dos trabajadores como máximo realizan la transformación a la vez. Borrar una foto libera cuota.

No es la arquitectura final de una galería de gran volumen. Antes de ampliarla, migrar binarios a almacenamiento de objetos privado, acordar retención y revocación de acceso y revisar capacidad. Las pruebas actuales usan imágenes ficticias; no certifican tratamiento de fotografías personales ni cumplimiento legal.

El asistente recibe también fecha/notas de hasta 20 controles del mismo paciente ordenados por fecha descendente; no recibe fotos, metadatos de subida ni identificadores añadidos. Los campos de texto pueden contener lo escrito por el usuario; usar información ficticia durante el piloto. La respuesta no equivale a historia clínica completa.

## Migración y despliegue

Migración aditiva `shared_care_20261014`, posterior a `circle_email_20261014`: crea care_controls, circle_photos y una fila de bloqueo de cuota. No modifica las fichas o correos existentes. El Start Command habitual `alembic upgrade head && uvicorn ...` aplica el esquema antes de iniciar el servidor. No necesita variables nuevas ni cuentas de almacenamiento adicionales.

El incremento ya fue publicado mediante Backend #7 y Frontend #4. El registro de entrega documentó disponibilidad de las rutas y despliegue del frontend. Para cambios posteriores, comprobar primero backend y migración antes de publicar una interfaz dependiente.

## Verificación

48/48 pruebas Python aprobadas. Incluyen CRUD compartido y versiones obsoletas, rechazo de escritura del Adulto mayor, acceso ajeno y sin sesión, rechazo de SVG e imágenes fuera de dimensiones, límite de cuerpo, JPEG normalizado, cuota del círculo y espacio liberado al borrar. El contexto IA incluye controles autorizados y no llama al proveedor para un usuario ajeno. Base SQLite efímera con claves foráneas; no demuestra concurrencia real ni compatibilidad de migración ejecutada en PostgreSQL. Se generó adicionalmente SQL PostgreSQL en modo offline.

Fuentes de biblioteca: https://pypi.org/project/pillow/ y https://pillow.readthedocs.io/en/stable/reference/Image.html .
