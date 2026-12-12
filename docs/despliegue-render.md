# Despliegue del backend en Render

El [Blueprint](../render.yaml) define un servicio Python para `main`, con Python 3.12, plan Free y región Ohio. Instala `requirements.txt`, aplica Alembic antes de iniciar Uvicorn y comprueba `/ready`. Revisa por separado la configuración del servicio existente. El entorno del Blueprint conserva las rutas de documentación habilitadas.

## Variables por función

| Función | Variables y uso |
| --- | --- |
| Servicio y base | `PYTHON_VERSION` selecciona el runtime. `DATABASE_URL` configura PostgreSQL, `DATABASE_SSL` controla TLS y `JWT_SECRET` firma los tokens. |
| Entorno | `ENVIRONMENT` controla las rutas de documentación. `DEBUG` y `DB_ECHO` corresponden al diagnóstico. Mantén ambos desactivados con datos reales. `CORS_ORIGINS` enumera los orígenes autorizados. Usa orígenes explícitos, sin comodines. |
| Correo | `EMAIL_ENABLED` activa el envío. `BREVO_API_KEY` autoriza la API HTTPS del proveedor y `EMAIL_FROM` identifica el remitente. |
| Asistente | `AI_ENABLED` habilita el asistente. `NVIDIA_API_KEY` autoriza al proveedor, `AI_MODEL` selecciona el modelo y `AI_TIMEOUT_SECONDS` limita el tiempo total de espera. |
| Noticias | `NEWS_BRIDGE_KEY` protege las operaciones de integración. `NEWS_INGEST_ENABLED` inicia la ingesta y `NEWS_AUTO_PUBLISH` permite la publicación automática. `GEMINI_API_KEY`, `GEMINI_MODEL` y `GEMINI_FALLBACK_MODEL` configuran Gemini. `NEWS_RSS_FEEDS` selecciona fuentes y `NEWS_INGEST_INTERVAL_HOURS`, `NEWS_INGEST_BATCH_SIZE` y `NEWS_INGEST_DAILY_CAP` ajustan la frecuencia y el volumen. |
| Avisos | `FCM_SERVICE_ACCOUNT_JSON` habilita el envío móvil si la cuenta de servicio es válida. `PUSH_ENABLED`, `PUSH_PUBLIC_KEY`, `PUSH_PRIVATE_KEY` y `PUSH_SUBJECT` configuran Web Push de compatibilidad. `PUSH_SUBJECT` se deja vacío por defecto. Mientras esté vacío, Web Push queda deshabilitado y FCM se configura por separado. |
| Vinculación QR | `ELDER_PAIRING_ENABLED` activa la vinculación, `ELDER_PAIRING_TTL_MINUTES` modifica la vigencia y `PAIRING_PEPPER` configura el secreto de los códigos. Si se omite, se deriva de `JWT_SECRET`. `ELDER_PAIRING_TRUST_FORWARDED_FOR` habilita el uso de la IP reenviada. |
| Spike y simulación | `SPIKE_ENABLED` habilita Spike. `SPIKE_APP_ID`, `SPIKE_API_KEY` y `SPIKE_API_BASE_URL` configuran el proveedor. `SPIKE_WEBHOOK_SECRET` solo se configura si se usan webhooks. `CONSENT_POLICY_VERSION` identifica la política exigida para consentimiento. `WEARABLE_SIMULATOR_ENABLED` controla el simulador por separado. |
| Consola y soporte | `CONSOLE_INTEGRATION_ENABLED` activa la sincronización, `CONSOLE_BASE_URL` configura su origen HTTPS, `ADMIN_INTEGRATION_TOKEN` autoriza a la consola y `CONSOLE_SYNC_INTERVAL_SECONDS` fija el intervalo. `SUPPORT_BRIDGE_KEY` autoriza el canal de soporte. `ADMIN_APP_NOTIFY_TOKEN` protege la entrada de avisos administrativos y `ADMIN_RATE_LIMIT_PER_MINUTE` limita esas solicitudes. |
| Términos | `TERMS_VERSION` y `TERMS_URL` identifican el documento de términos que expone la API. |

Los nombres y validaciones están en [config.py](../app/core/config.py). Configura las credenciales en el servicio de destino. El plazo de NVIDIA tiene un valor predeterminado de 60 segundos y admite de 10 a 120 segundos.

## Comprobar una publicación

1. Confirma la rama, la revisión y la base de destino. Revisa las dependencias de Alembic y protege la base antes de aplicar cambios.
2. Revisa los logs de Alembic y Uvicorn. Si falla una migración, el comando del Blueprint detiene el arranque antes de Uvicorn. Identifica el error y el estado de la revisión aplicada antes de reintentar. Evita borrar tablas o hacer un downgrade sin revisar los datos, el respaldo y el efecto de la reversión.
3. Cuando Render indique que el despliegue está activo, comprueba `/health` y `/ready`. Recorre las rutas afectadas con cuentas de prueba autorizadas y ajenas a la ficha antes de distribuir una APK que dependa del cambio.
4. Si cambió el correo o FCM, revisa el diagnóstico de configuración y comprueba por separado la recepción en el destino de prueba. La aceptación del proveedor solo acredita que recibió la solicitud.

[Diagnóstico de correo](modulos/circulo-y-correo.md) · [Avisos Android](modulos/avisos.md) · [Noticias](news_gemini.md) · [Spike](spike.md)
