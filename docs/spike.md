# Spike en el backend de AgeCare

La integración arranca desactivada. El simulador tiene un flag propio. Este cambio incorpora el flujo HTTP del backend. La activación con una cuenta, un dispositivo y un entorno de staging requiere verificar el contrato del proveedor.

## Configuración

En local carga las variables en `.env` dentro de `codigo/backend`. En staging carga las mismas variables en **Render → servicio backend de staging → Environment**. Usa valores distintos por entorno y conserva las claves en el servidor. Reinicia el backend al cambiar la configuración.

| Variable | Valor inicial | Origen o uso |
| --- | --- | --- |
| `SPIKE_ENABLED` | Vacío equivale a `false` | Activa las rutas de Spike. |
| `SPIKE_APP_ID` | Vacío | Identificador numérico de la aplicación en el panel de Spike. |
| `SPIKE_API_KEY` | Vacío | Clave HMAC de la aplicación en Spike. Mínimo 16 caracteres. |
| `SPIKE_WEBHOOK_SECRET` | Vacío | Clave de firma del webhook en Spike. Mínimo 32 caracteres. |
| `SPIKE_API_BASE_URL` | Vacío | Base HTTPS con versión. La [referencia pública](https://docs.spikeapi.com/api-docs/authentication) usa `https://app-api.spikeapi.com/v3`. |
| `WEARABLE_SIMULATOR_ENABLED` | Vacío equivale a `false` | Activa la ingesta simulada cuando corresponde al entorno. |
| `CONSENT_POLICY_VERSION` | Vacío | Versión oficial aprobada por la empresa. En blanco bloquea el otorgamiento con `409 CONSENT_POLICY_NOT_CONFIGURED`. |

Con Spike habilitado, `DB_ECHO` debe estar desactivado para proteger los datos de salud en SQL. Mantén desactivada la captura de cuerpos HTTP y evita el registro de cabeceras y tokens en proxies u observabilidad.

## Flujo de la API

- El familiar propietario autoriza y revoca en `POST/DELETE /api/v1/patients/{id}/wearable/consent`. La política de roles está en `WEARABLE_ACCESS` y espera decisión de la empresa. AgeCare conserva versión, alcance, autor, rol y fechas de auditoría. La empresa debe resolver el texto legal, la retención y las condiciones de tratamiento antes de activar el flujo con datos reales.
- `POST /api/v1/patients/{id}/wearable` abre una vinculación pendiente con un identificador aleatorio por intento de vinculación. El webhook firmado de creación de integración la activa y la asocia al proveedor que la confirma. Una asociación revocada queda cerrada. El estado efectivo se consulta en `GET /api/v1/patients/{id}/wearable/status`.
- Flutter llama a `POST /api/v1/patients/{id}/wearable/spike-connection` y pasa `application_id`, `end_user_id` y `signature` al SDK de Spike. La clave HMAC permanece en el servidor. La firma está ligada a la vinculación y carece de vencimiento propio. La respuesta usa `Cache-Control: private, no-store`.
- La ruta de compatibilidad `POST /api/v1/patients/{id}/wearable/spike-session` conserva el intercambio por un JWT del mismo sujeto con hasta 15 minutos de vigencia restante.
- En Android e iOS la tarjeta habilita la vinculación tras consultar el estado del backend. Para forzar el conector inactivo en pruebas usa `--dart-define=SPIKE_FORCE_NOOP=true`. El alta solicita pasos y pulso e inicia una carga inicial con `days: 1`. El teléfono debe contener los datos de la persona de la ficha.
- `POST /api/v1/integrations/spike/webhook` acepta un arreglo firmado de hasta 256 KiB y 100 notificaciones. Para cambios de registros consulta Time Series con credencial de servidor. Deduplica por `event_id` y deriva un identificador determinista cuando el aviso lo omite. Inserta una sola lectura por ficha, tipo, instante y fuente. Un fallo transitorio deja el evento sin confirmar para que Spike reintente. [Webhooks](https://docs.spikeapi.com/api-docs/webhooks) · [Time Series](https://docs.spikeapi.com/api-reference/query-timeseries)
- La revocación corta consultas nuevas y escrituras de AgeCare. Las lecturas previas y la auditoría se conservan. El retiro remoto de permisos, la desconexión efectiva del proveedor y el manejo de JWT en circulación requieren confirmación con la cuenta de Spike.

## Activación en staging

1. Confirma el proveedor y plataforma elegidos, el contrato de datos, la política de consentimiento y la versión oficial.
2. Comprueba la migración en PostgreSQL 16 desechable. En staging aplica `alembic upgrade head` con `SPIKE_ENABLED=false` antes de habilitar la API. La revisión rechaza el downgrade cuando existen registros de la integración, para preservar los datos.
3. Configura las variables de staging y registra **Main Webhook URL** en el panel de Spike con `https://<api-de-staging>/api/v1/integrations/spike/webhook`. Usa la clave **Webhook Signature Key** de esa aplicación. [Configuración de Spike](https://docs.spikeapi.com/api-docs/configuration)
4. Habilita Spike en staging, verifica la firma válida, el rechazo de una firma inválida y el envío repetido. Spike confirma la entrega con HTTP 200.
5. Usa una ficha ficticia para verificar consentimiento, firma del usuario, vinculación, lecturas, unidades, latencia y revocación con un dispositivo autorizado. Comprueba qué ocurre con eventos fuera de orden, correcciones de registros y reintentos.

## Suposiciones que requieren la cuenta real

- API v3 y credenciales de la cuenta para el alta móvil. Comprueba también el canje por JWT breve si hay clientes que usan la ruta de compatibilidad.
- Formato de firma hexadecimal, eventos y alcance de `event_id`, lotes, orden y duplicados. Verifica que el proveedor SDK elegido emita una notificación fiable que permita activar la vinculación.
- Consulta Time Series con filtro de proveedor, base temporal `start_at` o `from_timestamp`, offsets y duraciones en milisegundos, valores numéricos, resultados vacíos y exactitud de los límites del intervalo. Verifica disponibilidad y unidades de `heartrate` (bpm), `spo2` (porcentaje) y `steps` (conteo). La ingesta toma la primera muestra de cada instante y requiere decidir cómo tratar correcciones del proveedor. [Métricas de Spike](https://docs.spikeapi.com/technical-references/metrics_matrix)
- Volúmenes de carga y backfill. La consulta comienza en el último de los instantes de consentimiento y vinculación; cada serie admite hasta 4096 muestras y 512 KiB por respuesta. Confirma que las ventanas de staging entren en esos límites y permanezcan dentro del tiempo de respuesta del webhook. La batería se conserva como opcional hasta identificar un campo documentado.

## Verificación en PostgreSQL 16

Usa un contenedor propio con nombre único, sin volumen persistente, publicado solo en `127.0.0.1` en un puerto libre, con contraseña aleatoria ficticia y una base cuyo nombre comience por `agecare_spike_`. Configura `DATABASE_SSL=false` solo para ese contenedor. Aplica a la base vacía `alembic upgrade head`, `alembic downgrade -1`, `alembic upgrade head` y un segundo `alembic upgrade head`.

Con `SPIKE_TEST_POSTGRES_DSN` apuntando al mismo contenedor, ejecuta `python -m pytest -q tests/test_spike.py`. La suite verifica PostgreSQL 16 y la revisión de Alembic antes de sembrar datos ficticios. Usa dobles HTTP para Spike y comprueba el índice parcial directamente en la base. Elimina el contenedor de pruebas al finalizar.

La revisión define su DDL explícitamente. Si se prepara una revisión futura con `alembic revision --autogenerate`, registra `app.models.spike` en las importaciones de modelos de Alembic antes de comparar esquemas. El router lo registra al arrancar la aplicación.
