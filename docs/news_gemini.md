# Noticias positivas con Gemini

El backend solicita noticias en español con Google Search y una respuesta JSON estructurada. Envía una instrucción editorial y el tamaño del lote. La petición se construye sin datos de pacientes, cuentas ni conversaciones. Cada noticia debe pasar las mismas reglas de fecha, contenido y URL HTTPS que la curación manual. Además, la URL canónica debe coincidir con una fuente devuelta en los metadatos de búsqueda. El backend no abre los enlaces.

Los registros se guardan en `news_items` con `provider=gemini` y `status=draft`. La restricción única de URL también evita duplicados con la curación manual. El tope cuenta las noticias creadas por Gemini desde las 00:00 UTC, incluso después de su aprobación, rechazo o publicación.

## Configuración en Render

| Variable | Dónde ponerla | Predeterminado | Valor para activar |
|---|---|---|---|
| `NEWS_INGEST_ENABLED` | Servicio backend → Environment | `false` (vacío también apaga) | `true` |
| `GEMINI_API_KEY` | Servicio backend → Environment | Vacía | Clave secreta de Gemini con acceso al modelo y a Google Search |
| `GEMINI_MODEL` | Servicio backend → Environment | Vacío | Identificador habilitado que combine Search con salida estructurada, por ejemplo `gemini-3.8-flash` si está disponible en la cuenta |
| `NEWS_INGEST_INTERVAL_HOURS` | Servicio backend → Environment | `12` | Opcional. Entero ≥ 1 |
| `NEWS_INGEST_BATCH_SIZE` | Servicio backend → Environment | `5` | Opcional. Entero entre 1 y 50 |
| `NEWS_INGEST_DAILY_CAP` | Servicio backend → Environment | `10` | Opcional. Entero ≥ 1 |

Configura las tres primeras variables, mantén `DB_ECHO=false` y aplica los cambios al servicio. El arranque valida el formato de la clave y del modelo localmente. Google comprueba credenciales, permisos y disponibilidad durante la petición. La compatibilidad depende del modelo. [Documentación de Google sobre salida estructurada con herramientas](https://ai.google.dev/gemini-api/docs/structured-output#tools)

Cada proceso inicia un ciclo en segundo plano al arrancar y espera el intervalo configurado después de cada ciclo. El proceso debe estar activo para ejecutar la tarea. Varias réplicas pueden solicitar propuestas simultáneamente y generar cargos. El bloqueo transaccional en PostgreSQL protege el tope de inserciones compartido. El tope limita borradores, no solicitudes facturables.

## Ejecución y revisión editorial

1. Para disparar un ciclo, envía `POST /api/v1/admin/news/ingest` sin cuerpo. Usa la cabecera existente `X-Agecare-News-Key` con el secreto administrativo `NEWS_BRIDGE_KEY` del backend (mínimo 32 caracteres). Una respuesta como `{"created": 2}` cuenta los borradores guardados. Cero puede indicar función apagada, cupo agotado, duplicados, candidatos descartados o fallo del proveedor. Ante errores del proveedor se registra un aviso fijo sin clave ni cuerpo.
2. Consulta los borradores en `GET /api/v1/news/bridge/items?status=draft` con la misma cabecera. Contrasta título, resumen, fecha y atribución con el artículo original. La IA puede inventar datos o vincular una fuente que trata otro tema. Un enlace de búsqueda puede redirigir y dos enlaces diferentes pueden referirse al mismo artículo. Rechaza las propuestas que no puedas verificar.
3. Para aprobar, envía `{"status":"approved"}` a `POST /api/v1/news/bridge/items/{id}/status`. La publicación requiere una segunda petición explícita con `{"status":"published"}`. Solo entonces la noticia puede aparecer en el feed.
