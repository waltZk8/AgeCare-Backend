# Spike en el backend de AgeCare

La integración arranca desactivada y el simulador tiene su propio flag. El servidor lee los datos por consulta (`POST .../wearable/sync`); el webhook es opcional.

## Estado verificado (14-12-2026)

- Probado de punta a punta en un emulador con Health Connect Toolbox: Toolbox, Health Connect, Spike, servidor y app. El pulso se comprobó de punta a punta; oxígeno, pasos y sueño se probaron con valores de ejemplo.
- Probado también desde un reloj Wear OS emulado con una app puente de prueba que no forma parte del producto.
- Sin probar: un reloj físico y un volumen real de datos.
- Limitación conocida: la deduplicación incluye la hora de la muestra. Si Spike la entrega primero redondeada a la hora y luego con la hora exacta, se guardan dos filas y los pasos del día se inflan.

## Configuración

En local carga las variables en `.env` dentro de `codigo/backend`. En staging carga las mismas variables en **Render → servicio backend de staging → Environment**. Usa valores distintos por entorno y conserva las claves en el servidor. Reinicia el backend al cambiar la configuración.

| Variable | Valor inicial | Origen o uso |
| --- | --- | --- |
| `SPIKE_ENABLED` | Vacío equivale a `false` | Activa las rutas de Spike. |
| `SPIKE_APP_ID` | Vacío | Identificador numérico de la aplicación en el panel de Spike. |
| `SPIKE_API_KEY` | Vacío | Clave HMAC de la aplicación en Spike. Mínimo 16 caracteres. |
| `SPIKE_WEBHOOK_SECRET` | Vacío | Opcional. Firma del webhook (mínimo 32 caracteres). Sin ella, el webhook responde 401. |
| `SPIKE_API_BASE_URL` | Vacío | Base HTTPS con versión. La [referencia pública](https://docs.spikeapi.com/api-docs/authentication) usa `https://app-api.spikeapi.com/v3`. |
| `WEARABLE_SIMULATOR_ENABLED` | Vacío equivale a `false` | Activa la ingesta simulada cuando corresponde al entorno. |
| `CONSENT_POLICY_VERSION` | Vacío | Versión oficial aprobada por la empresa. En blanco bloquea el otorgamiento con `409 CONSENT_POLICY_NOT_CONFIGURED`. |

Con Spike habilitado, `DB_ECHO` debe estar desactivado para proteger los datos de salud en SQL. Mantén desactivada la captura de cuerpos HTTP y evita el registro de cabeceras y tokens en proxies u observabilidad.

## Flujo de la API

- El familiar propietario autoriza y revoca en `POST/DELETE /api/v1/patients/{id}/wearable/consent`. La política de roles está en `WEARABLE_ACCESS` y espera decisión de la empresa. AgeCare conserva versión, alcance, autor, rol y fechas de auditoría. La empresa debe resolver el texto legal, la retención y las condiciones de tratamiento antes de activar el flujo con datos reales.
- `POST /api/v1/patients/{id}/wearable` abre una vinculación pendiente con un identificador aleatorio por intento de vinculación. La consulta de sincronización la activa al encontrar un proveedor no roto y guarda su identificador. El webhook opcional también permite confirmar la vinculación. Una asociación revocada queda cerrada. El estado efectivo se consulta en `GET /api/v1/patients/{id}/wearable/status`.
- Flutter llama a `POST /api/v1/patients/{id}/wearable/spike-connection` y pasa `application_id`, `end_user_id` y `signature` al SDK de Spike. La clave HMAC permanece en el servidor. La firma está ligada a la vinculación y carece de vencimiento propio. La respuesta usa `Cache-Control: private, no-store`.
- La ruta de compatibilidad `POST /api/v1/patients/{id}/wearable/spike-session` conserva el intercambio por un JWT del mismo sujeto con hasta 15 minutos de vigencia restante.
- En Android e iOS la tarjeta habilita la vinculación tras consultar el estado del backend. Para forzar el conector inactivo en pruebas usa `--dart-define=SPIKE_FORCE_NOOP=true`. El alta solicita pasos y pulso e inicia una carga inicial con `days: 1`. El teléfono debe contener los datos de la persona de la ficha.
- `POST /api/v1/patients/{id}/wearable/sync` consulta [User Information](https://docs.spikeapi.com/api-reference/user-info) y [Time Series](https://docs.spikeapi.com/api-reference/query-timeseries) para traer pulso y pasos. Solo puede llamarlo la persona mayor con consentimiento vigente y vinculación abierta. Devuelve el estado y el número de lecturas nuevas. Si todavía no hay un proveedor sano, devuelve cero. La ventana parte del más reciente entre consentimiento, vinculación, última sincronización menos 24 h (si existe) y ahora menos 72 h. Cada tramo admite hasta 4096 muestras y 512 KiB y se subdivide si excede esos límites. La consulta y la ingesta comparten un presupuesto de 20 s. Las muestras fuera de cada tramo se descartan. Antes de escribir se vuelven a comprobar rol, consentimiento y vinculación.
- Sueño y oxígeno requieren la aceptación explícita de `spike-sleep-oxygen-v2` en `POST /api/v1/patients/{id}/wearable/extended-consent`. El estado devuelve la versión disponible. La autorización anterior de pulso y pasos sigue usando `CONSENT_POLICY_VERSION` y conserva el vínculo. La autorización ampliada es independiente de los términos de la app y se cierra al revocar la autorización base.
- Con esa aceptación, el servidor consulta `spo2` y [List Sleeps](https://docs.spikeapi.com/api-reference/query-sleep-list) para traer registros recientes desde la vinculación y el consentimiento base, con un máximo de 72 h. El sueño se guarda en minutos, con fecha de término y las fases disponibles en los metadatos de la misma lectura. El panel usa la sesión más larga de cada fecha de término en Santiago. Una falla en las consultas ampliadas permite conservar pulso y pasos.
- Opcionalmente, `POST /api/v1/integrations/spike/webhook` acepta un arreglo firmado de hasta 256 KiB y 100 notificaciones. Para cambios de registros consulta Time Series con credencial de servidor. Deduplica por `event_id` y deriva un identificador determinista cuando el aviso lo omite. Inserta una sola lectura por ficha, tipo, instante y fuente. Un fallo transitorio deja el evento sin confirmar para que Spike reintente. [Webhooks](https://docs.spikeapi.com/api-docs/webhooks) · [Time Series](https://docs.spikeapi.com/api-reference/query-timeseries)
- La revocación corta consultas nuevas y escrituras de AgeCare. Las lecturas previas y la auditoría se conservan. El retiro remoto de permisos, la desconexión efectiva del proveedor y el manejo de JWT en circulación requieren confirmación con la cuenta de Spike.

## Activación en staging

1. Confirma el proveedor y plataforma elegidos, el contrato de datos, la política de consentimiento y la versión oficial.
2. Comprueba la migración en PostgreSQL 16 desechable. En staging aplica `alembic upgrade head` con `SPIKE_ENABLED=false` antes de habilitar la API. La revisión rechaza el downgrade cuando existen registros de la integración, para preservar los datos.
3. Configura las variables de staging. Solo si se requiere el webhook, registra **Main Webhook URL** en el panel de Spike con `https://<api-de-staging>/api/v1/integrations/spike/webhook` y configura su **Webhook Signature Key**. [Configuración de Spike](https://docs.spikeapi.com/api-docs/configuration)
4. Habilita Spike en staging y comprueba la consulta con las pruebas de dispositivo descritas abajo. Si habilitas el webhook, prueba además una firma válida, el rechazo de una firma inválida y el envío repetido.
5. Usa una ficha ficticia para verificar consentimiento, firma del usuario, vinculación, lecturas, unidades, latencia y revocación con un dispositivo autorizado. Comprueba qué ocurre con eventos fuera de orden, correcciones de registros y reintentos.

## Suposiciones que requieren la cuenta real

- API v3 y credenciales de la cuenta para el alta móvil. Comprueba también el canje por JWT breve si hay clientes que usan la ruta de compatibilidad.
- Formato de firma hexadecimal, eventos y alcance de `event_id`, lotes, orden y duplicados. Verifica que el proveedor SDK elegido emita una notificación fiable que permita activar la vinculación.
- Consulta Time Series con filtro de proveedor, base temporal `start_at` o `from_timestamp`, offsets y duraciones en milisegundos, valores numéricos, resultados vacíos y exactitud de los límites del intervalo. Verifica disponibilidad y unidades de `heartrate` (bpm), `spo2` (porcentaje) y `steps` (conteo). La ingesta toma la primera muestra de cada instante y requiere decidir cómo tratar correcciones del proveedor. [Métricas de Spike](https://docs.spikeapi.com/technical-references/metrics_matrix)
- Volúmenes de carga y backfill. Confirma el volumen y la demora reales del dispositivo. El límite de respuesta aplica a cada tramo, y la app permite volver a consultar si el proveedor todavía está procesando las lecturas. La batería se conserva como opcional hasta identificar un campo documentado.

## Verificación en PostgreSQL 16

Usa un contenedor propio con nombre único, sin volumen persistente, publicado solo en `127.0.0.1` en un puerto libre, con contraseña aleatoria ficticia y una base cuyo nombre comience por `agecare_spike_`. Configura `DATABASE_SSL=false` solo para ese contenedor. Aplica a la base vacía `alembic upgrade head`, `alembic downgrade -1`, `alembic upgrade head` y un segundo `alembic upgrade head`.

Con `SPIKE_TEST_POSTGRES_DSN` apuntando al mismo contenedor, ejecuta `python -m pytest -q tests/test_spike.py`. La suite verifica PostgreSQL 16 y la revisión de Alembic antes de sembrar datos ficticios. Usa dobles HTTP para Spike y comprueba el índice parcial directamente en la base. Elimina el contenedor de pruebas al finalizar.

La revisión define su DDL explícitamente. Si se prepara una revisión futura con `alembic revision --autogenerate`, registra `app.models.spike` en las importaciones de modelos de Alembic antes de comparar esquemas. El router lo registra al arrancar la aplicación.
