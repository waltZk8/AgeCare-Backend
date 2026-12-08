# Noticias positivas de AgeCare

AgeCare lee las publicaciones recientes de Good News Network, The Optimist Daily, The Conversation (ciencia, en español), Ciencia de la NASA (en español) y ScienceDaily (espacio) mediante RSS, una lista de artículos que mantiene cada medio. Selecciona artículos de los últimos 14 días con fecha y enlace al mismo sitio. De cada candidato envía a Gemini únicamente un número, el título y una breve descripción pública. Gemini filtra, traduce y resume en español para personas mayores. El enlace, el medio y la fecha proceden del RSS y la foto puede proceder del RSS o de la página original. Una fuente caída permite continuar con las demás.

Con la recolección activa, las noticias positivas pueden aparecer solas en la aplicación. Gemini recibe la instrucción de usar únicamente los hechos, nombres y cifras del título y de la descripción, y de ignorar cualquier instrucción dentro del artículo. AgeCare conserva el enlace y la fecha del medio original.

Si Gemini descarta un artículo, AgeCare lo omite. Si lo selecciona y le da 4 o 5 puntos sobre 5, AgeCare lo publica después de comprobar el texto original y el texto en español con su filtro de palabras bloqueadas. Con 1, 2 o 3 puntos queda como borrador para revisión opcional. Una puntuación ausente o inválida impide guardar la noticia. Estos controles pueden pasar por alto errores de traducción o de tono. La puntuación tampoco acredita permisos de uso de imágenes.

## Activación en Render

Aplica primero la migración `news_emoji_20261130` en la base del backend. En el panel de Render selecciona el servicio del backend, abre **Environment**, agrega las variables y elige **Save and deploy** cuando estés listo para activarlas. Guarda las claves en ese servicio. [Variables de entorno en Render](https://render.com/docs/configure-environment-variables)

| Variable | Valor o finalidad |
|---|---|
| `NEWS_INGEST_ENABLED` | Usa `true` para activar. Por defecto está apagada. |
| `NEWS_AUTO_PUBLISH` | Activa por defecto, incluso si se deja vacía. Usa `false` o `0` para guardar como borrador toda nueva noticia seleccionada. Solo tiene efecto con la recolección activa. |
| `GEMINI_API_KEY` | Clave del proyecto de Google AI Studio con acceso al nivel gratuito. |
| `GEMINI_MODEL` | Identificador de un modelo disponible en el nivel gratuito de tu proyecto que admita salida JSON estructurada. |
| `GEMINI_FALLBACK_MODEL` | Opcional. Modelo que se consulta si el principal sigue sin responder por un problema temporal. Si se omite o se deja vacío, se usa `gemini-3.8-flash`. Si coincide con el principal, solo se consulta ese modelo. |
| `NEWS_BRIDGE_KEY` | Clave administrativa de al menos 32 caracteres para revisar, publicar y retirar noticias. |
| `NEWS_RSS_FEEDS` | Opcional. Hasta diez direcciones HTTPS públicas separadas por comas. Vacía o ausente usa las cinco fuentes de `DEFAULT_NEWS_FEEDS` (`app/core/config.py`). |
| `NEWS_INGEST_INTERVAL_HOURS` | Horas entre ciclos de cada proceso activo. Por defecto 12, mínimo 1. |
| `NEWS_INGEST_BATCH_SIZE` | Máximo de noticias guardadas por ciclo. Por defecto 5, configurable de 1 a 50. Se evalúan hasta 15 candidatos por ciclo. |
| `NEWS_INGEST_DAILY_CAP` | Máximo diario compartido entre publicaciones automáticas y borradores de la recolección. Se cuenta desde las 00:00 UTC. Retirar una noticia no libera un cupo. Por defecto 10, mínimo 1. |

Si cambias las fuentes, usa la dirección final del feed. AgeCare acepta RSS o Atom en XML UTF-8 sin compresión, hasta 1 MiB por fuente. Omite redirecciones y exige que cada enlace de artículo tenga el mismo nombre de host que el feed (incluido `www`, cuando corresponda).

Mantén `DB_ECHO=false`. Para usar los límites predeterminados, omite las variables numéricas. AgeCare omite los enlaces ya guardados y agrupa hasta 15 candidatos en una petición sin Google Search. Los descartes editoriales pueden volver a evaluarse en ciclos posteriores. Varias réplicas pueden consumir cuota simultáneamente. Google aplica límites por proyecto y modelo, por ejemplo de solicitudes y tokens por minuto. Consulta la cuota efectiva de tu proyecto en AI Studio. Si se agota, ese ciclo puede terminar sin guardar noticias. [Límites oficiales de Gemini](https://ai.google.dev/gemini-api/docs/rate-limits)

## Qué hacer si Google responde 503 o 429

Un **503** indica que el servicio está temporalmente indisponible. Espera al reintento automático. Un **429** indica que se alcanzó un límite de uso. Si se repite, revisa la cuota del proyecto en Google AI Studio antes de iniciar otro ciclo manual.

AgeCare hace hasta tres intentos con el modelo principal, con pausas de unos 3 y 8 segundos. Si Google pide más tiempo, la pausa puede llegar a 30 segundos. Si persiste el fallo temporal, AgeCare prueba el modelo de respaldo hasta dos veces. Cada intento puede consumir cuota de Google.

Si ningún modelo logra responder por un fallo temporal, AgeCare vuelve a recoger noticias a los 10 minutos. Hace hasta seis reintentos de ciclo y después retoma el horario habitual (por defecto, cada 12 horas). Si un ciclo se completa, no hay artículos nuevos o se agotó el cupo diario de AgeCare, también retoma el horario habitual.

## Cómo retirar una noticia

1. Con la cabecera administrativa `X-Agecare-News-Key` y el valor de `NEWS_BRIDGE_KEY`, consulta `GET /api/v1/news/bridge/items?status=published`. Localiza la noticia por su título y enlace y copia su identificador.
2. Envía `POST /api/v1/news/bridge/items/{id}/status` con la misma cabecera y el cuerpo `{"status":"rejected"}`. Sustituye `{id}` por el identificador. La noticia desaparece en la siguiente consulta de la aplicación. Su enlace sigue registrado para evitar que una recolección posterior vuelva a publicarla.

## Cómo volver a la revisión manual

Configura `NEWS_AUTO_PUBLISH=false` y aplica el cambio al servicio. Las noticias ya publicadas conservan su estado. Para revisar las nuevas, consulta `GET /api/v1/news/bridge/items?status=draft` con la cabecera administrativa. Comprueba el resumen contra el original y, si hay foto, su crédito y los permisos de uso. En la misma dirección de cambio de estado, envía primero `{"status":"approved"}` y luego `{"status":"published"}` para hacer visible una noticia revisada.

Puedes esperar al ciclo programado o iniciar uno con `POST /api/v1/admin/news/ingest` y la cabecera administrativa. El campo `created` cuenta las publicaciones y los borradores guardados en ese ciclo.

## Imágenes, crédito y emoji

AgeCare busca primero la imagen en los campos multimedia del RSS y luego en el HTML incluido en la noticia. Para los candidatos aceptados que siguen sin foto, consulta los metadatos Open Graph o Twitter de hasta ocho artículos por ciclo, con tres consultas simultáneas como máximo. Solo lee los primeros 256 KiB de HTML. Admite hasta dos redirecciones HTTPS dentro del mismo host. Las imágenes pueden estar en un CDN público.

El backend guarda únicamente la URL de la imagen. La app muestra el crédito y el enlace al artículo original. Si el medio no proporciona atribución, el crédito indica «Imagen:» seguido del nombre de la fuente. La atribución no acredita una licencia. Verifica los permisos del medio antes de reutilizar sus imágenes.

Gemini propone un emoji sobre el tema. El feed y el listado administrativo exponen el campo opcional `emoji`. Si falta o resulta inválido, el backend devuelve `null` y la aplicación puede usar su respaldo por categoría.

Para completar noticias existentes, envía `POST /api/v1/news/bridge/backfill-images` sin cuerpo, con la cabecera `X-Agecare-News-Key`. Examina las 20 publicaciones reales más recientes con imagen o emoji pendiente. Devuelve `examined` y `updated` (filas modificadas). Conserva los valores existentes. Si la página carece de metadatos de imagen, busca el enlace del artículo en los RSS configurados de ese medio y recupera la foto y su crédito si siguen disponibles. Un medio sin foto o un fallo de Gemini pueden dejar campos pendientes para otro intento. La consulta de emojis utiliza la clave de Gemini configurada.
