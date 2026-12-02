# Alertas de tomas, incidentes y relevo

Estas funciones usan la membresía del círculo: familia, cuidadora y médico pueden consultar y gestionar sus registros. El adulto mayor no los administra. No se integran dispositivos wearable.

## Migraciones

La cadena es `clinical_log_20261205` → `console_retry_20261206` → `dose_alerts_20261207` → `care_notes_20261208`. Aplicar las migraciones antes de iniciar una versión que consulte las tablas nuevas. Hay una sola cabeza. Las migraciones de alertas y notas son aditivas; sus retrocesos rechazan tablas con registros para evitar perder el historial sin respaldo. El retroceso de la cola de consola también protege su historial de envío.

## Alertas de dosis sin confirmación

`app.jobs.dose_alerts.detect_due` selecciona tomas materializadas en `scheduled_doses`, pendientes y de fichas activas, cuyo horario UTC más tolerancia ya venció. La restricción única por `dose_id` evita duplicados. En PostgreSQL la selección utiliza bloqueo de filas con `SKIP LOCKED`; SQLite permite verificar la lógica y la unicidad, pero no reproduce ese bloqueo.

| Variable | Predeterminado | Alcance |
|---|---|---|
| `DOSE_ALERTS_ENABLED` | `true` | Inicia la detección y el despacho durante el ciclo de vida de FastAPI |
| `DOSE_ALERT_TOLERANCE_MINUTES` | `60` | Tolerancia de 0 a 525600 minutos |
| `DOSE_ALERT_MAX_AGE_HOURS` | `24` | Antigüedad máxima (1 a 8760 horas) de una toma pendiente para generar alerta; las más antiguas se ignoran, así un servidor que estuvo apagado no avisa por dosis de días atrás |
| `DOSE_ALERT_POLL_SECONDS` | `60` | Intervalo de cada bucle, de 10 a 3600 segundos |

Detección y push corren en bucles separados para que un proveedor lento no retrase el próximo escaneo. Cada escaneo procesa hasta 200 tomas antiguas; una acumulación mayor necesita varios ciclos. No existe garantía de aviso instantáneo: influyen el intervalo, la carga, el proceso activo y el proveedor de notificaciones.

El aviso usa el mecanismo existente y un texto genérico, sin nombre del medicamento, dosis ni diagnóstico. Un intento de push por alerta se registra antes de llamar al proveedor; varias alertas del mismo círculo en un despacho comparten aviso. Una caída tras registrar el intento puede impedir ese push. La alerta permanece en la base y en Avisos hasta atenderla, aunque el push falle. No se acredita entrega al dispositivo por haber intentado enviarlo.

La generación del calendario de medicación conserva su horizonte existente de 14 días. La operación prolongada requiere el generador idempotente `app.jobs.medication_schedule`, además de la renovación que hacen las rutas de medicación. El detector no reconstruye por sí mismo tomas que nunca fueron materializadas. La supervisión del generador y de los bucles en un servidor publicado queda como verificación operativa pendiente; no se publicó ni se llamó a servicios reales durante esta entrega local.

Todas estas rutas llevan el prefijo configurado de API (por defecto `/api/v1`):

- `GET /patients/{patient_id}/dose-alerts?page=1`: historial de alertas, 20 por página.
- `POST /patients/{patient_id}/dose-alerts/{alert_id}/attend`: conserva quién atendió y cuándo; repetir no cambia la primera atención.

Atender **no registra administración** ni cambia el estado de la toma. La falta de confirmación tampoco prueba que el medicamento no se administró. La pantalla diferencia esos estados. Se encuentra desde Salud → Alertas y relevo → Alertas de tomas y desde Avisos.

## Incidentes y relevo

- `GET /patients/{patient_id}/care-notes?page=1&kind=incident`: consulta paginada; `kind` es opcional (`incident` o `handover`).
- `POST /patients/{patient_id}/care-notes`: requiere `client_id` UUID, `kind` y `body` de 1 a 1200 caracteres. Un incidente requiere `incident_type` de 1 a 60 caracteres; un relevo no lleva ese campo. `occurred_at` es opcional; si se envía, debe incluir zona horaria y no superar en más de cinco minutos la hora del servidor. Se normaliza a UTC; si se omite, se usa la hora del servidor.

El servidor determina la autoría. Las notas son inmutables a través de esta API: no hay rutas de edición ni borrado. Repetir el mismo `client_id`, autor, círculo y contenido devuelve el registro existente; cambiar el contenido con la misma clave responde 409. La app conserva texto y clave ante un envío sin confirmar y permite reintentar ese mismo envío.

Acceso: Salud → Alertas y relevo → Incidentes y relevo. Estas notas no se envían a la consola y no generan un nuevo tipo de push. Sus listados y los de alertas usan `Cache-Control: private, no-store`.

## Alcance de las verificaciones

Los informes `INFORME_ENTREGA_F.md`, `INFORME_ENTREGA_G.md` e `INFORME_ENTREGA_H.md` en la raíz de `codigo` registran los comandos, resultados y límites de la ejecución local. Las pruebas con dobles del proveedor no certifican FCM en teléfono, permisos del sistema, pantalla apagada ni despliegue.
