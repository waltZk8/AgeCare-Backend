# Fotos del círculo y controles por fecha

**Estado:** publicado mediante Backend #7 y Frontend #4. La verificación descrita conserva la fecha y alcance del incremento. [Índice](../README.md) · [Estado y evidencia](../estado-y-evidencia.md).

Incremento del 15 de octubre de 2026. Walter eligió registrar controles con fecha y notas, sin archivos. Las fotos familiares sí se cargan y se comparten entre cuentas autorizadas.

El diagnóstico y la verificación local del 24 de noviembre se encuentran en el [informe F1 de fotos y urgencias](f1-fotos-colores.md).

## Contratos

- GET/POST `/api/v1/patients/{patient_id}/controls`: fechas y notas; listado paginado de 20 y máximo 200 registros por círculo.
- PATCH `/controls/{control_id}`: fecha, notas y versión. Una edición obsoleta responde 409, sin sobrescribir la edición ajena.
- DELETE `/controls/{control_id}?version=N`: eliminación con comprobación de versión.
- GET `/photos`: metadatos de hasta 20 fotos; no incluye los binarios.
- POST `/photos`: JSON con `caption` e `image_base64` de imagen raster. El cuerpo se lee con un límite de 3 MiB; imagen original decodificada hasta 2 MiB y 12 megapíxeles. No admite SVG, GIF ni imágenes animadas.
- GET `/photos/{photo_id}`: JPEG en base64 únicamente para un integrante autenticado del paciente correspondiente; no hay URL pública. Cache-Control private, no-store.
- DELETE `/photos/{photo_id}`: familiar autor o familiar responsable.

## Permisos

| Operación | Familia | Cuidador | Médico | Adulto mayor | Cuenta ajena |
|---|---|---|---|---|---|
| Ver controles del círculo | Sí | Sí | Sí | Sí | No |
| Ver fotos del círculo | Sí | Sí | No | Sí | No |
| Crear/editar/eliminar fecha y notas de control | Sí | Sí | Sí | No | No |
| Publicar foto familiar | Sí | Sí | No | No | No |
| Eliminar foto | Autor o responsable | No | No | No | No |

La autorización se valida contra la membresía, no contra el perfil elegido al registrarse. Un control es una fecha con notas; no crea una prescripción, una notificación ni una tarea de administración de medicamentos.

## Almacenamiento y límites

Para este piloto de presupuesto adicional cero se guardan JPEG reducidos en PostgreSQL, fuera del disco efímero de Render. Pillow 12.3.0 valida la imagen, aplica orientación, limita a 1200×1200, convierte a RGB y vuelve a codificar sin metadatos originales. Máximo 512 KiB guardados por foto, 20 fotos por círculo y 200 fotos globales (hasta 100 MiB de binarios). La fila `photo_storage_lock` serializa la comprobación de cuota en PostgreSQL. Dos trabajadores como máximo realizan la transformación a la vez. Borrar una foto libera cuota.

No es la arquitectura final de una galería de gran volumen. Antes de ampliarla, migrar binarios a almacenamiento de objetos privado, acordar retención y revocación de acceso y revisar capacidad. Las pruebas actuales usan imágenes ficticias; no certifican tratamiento de fotografías personales ni cumplimiento legal.

El asistente recibe también fecha/notas de hasta 20 controles del mismo paciente ordenados por fecha descendente; no recibe fotos, metadatos de subida ni identificadores añadidos. Los campos de texto pueden contener lo escrito por el usuario; usar información ficticia durante el piloto. La respuesta no equivale a historia clínica completa.

## Migración y despliegue

Migración aditiva `shared_care_20261014`, posterior a `circle_email_20261014`: crea care_controls, circle_photos y una fila de bloqueo de cuota. No modifica las fichas o correos existentes. El Start Command habitual `alembic upgrade head && uvicorn ...` aplica el esquema antes de iniciar el servidor. No necesita variables nuevas ni cuentas de almacenamiento adicionales.

El incremento ya fue publicado mediante Backend #7 y Frontend #4. El registro de entrega documentó disponibilidad de las rutas y despliegue del frontend. Para cambios posteriores, comprobar primero backend y migración antes de publicar una interfaz dependiente.

## Verificación

48/48 pruebas Python aprobadas. Incluyen CRUD compartido y versiones obsoletas, rechazo de escritura del Adulto mayor, acceso ajeno y sin sesión, rechazo de SVG e imágenes fuera de dimensiones, límite de cuerpo, JPEG normalizado, cuota del círculo y espacio liberado al borrar. El contexto IA incluye controles autorizados y no llama al proveedor para un usuario ajeno. Base SQLite efímera con claves foráneas; no demuestra concurrencia real ni compatibilidad de migración ejecutada en PostgreSQL. Se generó adicionalmente SQL PostgreSQL en modo offline.

Fuentes de biblioteca: https://pypi.org/project/pillow/ y https://pillow.readthedocs.io/en/stable/reference/Image.html .
