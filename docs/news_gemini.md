# Noticias positivas de AgeCare

AgeCare lee las publicaciones recientes de Good News Network y The Optimist Daily mediante RSS, una lista de artículos que mantiene cada medio. Selecciona artículos de los últimos 14 días con fecha y enlace al mismo sitio. De cada candidato envía a Gemini únicamente un número, el título y una breve descripción pública. Gemini filtra, traduce y resume en español para personas mayores. El enlace, el medio, la fecha y la foto proceden del RSS. Una fuente caída permite continuar con las demás.

Cada noticia seleccionada queda como borrador. Una persona debe revisar el artículo original, la fidelidad de la traducción y el tono antes de publicarlo. Si hay una foto, comprueba el crédito y los permisos de uso.

## Activación en Render

Aplica primero la migración `news_images_20261128` en la base del backend. En el panel de Render selecciona el servicio del backend, abre **Environment**, agrega las variables y elige **Save and deploy** cuando estés listo para activarlas. Guarda las claves en ese servicio. [Variables de entorno en Render](https://render.com/docs/configure-environment-variables)

| Variable | Valor o finalidad |
|---|---|
| `NEWS_INGEST_ENABLED` | Usa `true` para activar. Por defecto está apagada. |
| `GEMINI_API_KEY` | Clave del proyecto de Google AI Studio con acceso al nivel gratuito. |
| `GEMINI_MODEL` | Identificador de un modelo disponible en el nivel gratuito de tu proyecto que admita salida JSON estructurada. |
| `NEWS_BRIDGE_KEY` | Clave administrativa de al menos 32 caracteres para revisar y publicar borradores. |
| `NEWS_RSS_FEEDS` | Opcional. Hasta diez direcciones HTTPS públicas separadas por comas. Vacía o ausente usa `https://www.goodnewsnetwork.org/feed/` y `https://www.optimistdaily.com/feed/`. |
| `NEWS_INGEST_INTERVAL_HOURS` | Horas entre ciclos de cada proceso activo. Por defecto 12, mínimo 1. |
| `NEWS_INGEST_BATCH_SIZE` | Máximo de borradores por ciclo. Por defecto 5, configurable de 1 a 50. Se evalúan hasta 15 candidatos por ciclo. |
| `NEWS_INGEST_DAILY_CAP` | Máximo de borradores automáticos desde las 00:00 UTC. Por defecto 10, mínimo 1. |

Si cambias las fuentes, usa la dirección final del feed. AgeCare acepta RSS o Atom en XML UTF-8 sin compresión, hasta 1 MiB por fuente. Omite redirecciones y exige que cada enlace de artículo tenga el mismo nombre de host que el feed (incluido `www`, cuando corresponda).

Mantén `DB_ECHO=false`. Para usar los límites predeterminados, omite las variables numéricas. AgeCare omite los enlaces ya guardados y agrupa hasta 15 candidatos en una petición sin Google Search. Los descartes editoriales pueden volver a evaluarse en ciclos posteriores. Varias réplicas pueden consumir cuota simultáneamente. Google aplica límites por proyecto y modelo, por ejemplo de solicitudes y tokens por minuto. Consulta la cuota efectiva de tu proyecto en AI Studio. Si se agota, ese ciclo puede crear cero borradores. [Límites oficiales de Gemini](https://ai.google.dev/gemini-api/docs/rate-limits)

## Revisión y publicación

Usa la cabecera administrativa `X-Agecare-News-Key` con el valor de `NEWS_BRIDGE_KEY` en estas operaciones.

1. Espera el ciclo automático o inicia uno con `POST /api/v1/admin/news/ingest`. El número `created` indica cuántos borradores se guardaron.
2. Abre la lista con `GET /api/v1/news/bridge/items?status=draft`. Comprueba el título y el resumen contra el original. Si la noticia o la imagen generan dudas, envía `{"status":"rejected"}` a `POST /api/v1/news/bridge/items/{id}/status`, sustituyendo `{id}` por el identificador del borrador.
3. Para aprobar una noticia revisada, envía `{"status":"approved"}` a esa misma dirección. Para hacerla visible en la aplicación, envía después `{"status":"published"}`. El feed de las familias y personas mayores muestra las noticias publicadas en su idioma.
