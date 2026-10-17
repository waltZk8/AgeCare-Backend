# Rutina compartida — 15 de octubre de 2026

**Estado:** publicado mediante Backend #9 y Frontend #7. El total de 61 pruebas pertenece a esta entrega; no se atribuyen a main los resultados del borrador de pulsera. [Índice](../README.md) · [Estado y evidencia](../estado-y-evidencia.md).

## Alcance y permisos

Actividades cotidianas por paciente, con título, fecha, hora de Santiago y notas opcionales. Familia, Cuidador y Médico integrantes crean, editan y eliminan. Adulto mayor consulta y puede marcar actividades como realizadas; puede deshacer su propia marca, pero no la de otra persona. Los editores pueden volver a Pendiente una actividad. No se edita el contenido de una actividad realizada sin volverla antes a Pendiente.

Cada operación valida membresía en servidor. Cuenta ajena recibe 403; una actividad inexistente o de otro paciente no se encuentra. La marca de realizada registra usuario y hora de servidor; no acredita cumplimiento físico, adherencia ni administración de medicamentos. No incluye prescripciones, recurrencias, avisos o integración con calendarios externos.

## Contrato

Prefijo `/api/v1/patients/{patient_id}/activities`:

- GET `?on=YYYY-MM-DD&page=N`: día de Santiago, 20 por página y has_more. Cada fila indica permisos; no-store.
- POST: title (2–120), notes (0–1200), activity_date, activity_time HH:MM y client_id UUID. Máximo 1000 actividades por círculo. La clave de reintento evita duplicar una creación; reutilizarla con contenido/autor diferente responde 409.
- PATCH `/{activity_id}`: contenido completo y versión actual, solo editores. Fecha y hora válidas entre 2000 y 2100.
- PATCH `/{activity_id}/status`: status pending/done y versión actual.
- DELETE `/{activity_id}?version=N`: solo editores. La versión rechaza modificaciones obsoletas; el cliente confirma antes de eliminar.

Se guarda el instante UTC con zona en PostgreSQL. La interfaz y el contrato reconstruyen día/hora en America/Santiago, independientemente de la zona del navegador. Se rechazan horas inexistentes y repetidas del cambio de hora, horas con segundos y zonas arbitrarias. Se utiliza explícitamente [tzdata 2026.5](https://pypi.org/project/tzdata/2026.5/) para que Windows y Linux compartan las mismas reglas; mantener esta dependencia actualizada cuando cambien las reglas IANA.

El asistente consulta hasta 20 actividades del mismo paciente, desde el día de referencia hasta antes de siete días después. Recibe título, día, hora, notas acotadas y estado declarado. El contexto indica los límites y zona; no incluye identificadores añadidos ni acceso de escritura. No equivale a agenda completa ni garantiza avisos.

## Migración y entrega

Migración aditiva routine_20261015 sobre marketplace_20261015; crea routine_activities e índices. No modifica fichas, fotos, controles ni consultas. Una misma versión controla contenido y cumplimiento, y se incrementa en cada cambio efectivo. Se usa bloqueo de fila y clave única para controlar reintentos.

Primero desplegar backend y comprobar Alembic, Live, /ready y rutas nuevas. Después publicar frontend. No requiere variables, servicios ni planes de pago. No se ejecutan scripts SQL directamente sobre Neon desde el agente.

## Evidencia

61/61 pruebas Python: siete grupos nuevos cubren CRUD, autorización, conflictos, cumplimiento y permisos del Adulto mayor, reintentos, fechas/DST, límites de consulta, orden/paginación y contexto IA autorizado. SQLite efímera no demuestra concurrencia PostgreSQL. SQL PostgreSQL generado offline.

QA local con interfaz, API y base efímeras reales entre Familia y Adulto mayor: crear, realizar, volver a pendiente, editar fecha/hora, leer desde otra cuenta, reingresar, cancelar/confirmar eliminación y limpiar al salir. Se verificaron también controles, fotos, voz sustituida y juegos previos. No se enviaron correos reales ni consultas NVIDIA. No se verificó teléfono físico o APK.

Límites: sin recurrencias o recordatorios; sin historial inmutable de versiones ni auditoría clínica. Los editores pueden borrar registros. Antes de datos reales se necesita una política de retención, consentimiento y trazabilidad acordada con la empresa.
