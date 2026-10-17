# Actividad 32: ingesta de telemetría y simulación de wearable

## Estado real de este incremento

- Implementado: almacenamiento, API autenticada, aislamiento por círculo, generación determinista local de frecuencia cardíaca, oxígeno y pasos; reintentos sin duplicación y consulta por día de Santiago.
- Implementado como conector: autenticación HMAC y consulta de series temporales Spike v3. Probado contra respuestas HTTP sustituidas, no contra el servicio de Spike.
- Pendiente: acceso gratuito/académico confirmado, vinculación/autorización del dispositivo con el usuario seudónimo en Spike y prueba real con el proveedor. **La actividad 32 no está acreditada al 100 % según su redacción actual.**
- Sin compras, suscripciones ni correos externos. Spike permanece deshabilitado por defecto.

## API y permisos

| Ruta bajo `/api/v1/patients/{patient_id}` | Permiso | Función |
|---|---|---|
| `GET /wearable?on=AAAA-MM-DD&page=1` | Miembro del círculo | Hasta 20 lecturas, modo, última importación del día y capacidades. `Cache-Control: private, no-store`. |
| `PUT /wearable/configuration` | Responsable con correo confirmado | `{mode, version, acknowledge_simulation}`. Modos `disabled`, `simulated`, `spike`. Consentimiento explícito para simulación. |
| `POST /wearable/sync` | Responsable con correo confirmado | `{day, version, client_id}`. Importación atómica de un día. Reutilizar `client_id` después de un timeout. |

El modo desactivado oculta el historial y evita nuevas importaciones, conservando los datos. Reactivar el mismo origen recupera su historial. Las lecturas simuladas nunca se devuelven como Spike. El rol declarado de cuenta no concede acceso a un paciente; se valida la membresía en cada operación.

## Persistencia y límites

Migración aditiva `wearable_20261017`, después de `routine_20261015`: `wearable_connections`, `wearable_readings`, `wearable_imports`. No modifica datos existentes.

- Clave seudónima aleatoria estable por conexión, sin nombres ni correos enviados a Spike. No se acepta un ID de usuario externo desde el navegador.
- Fuentes `simulated` y `spike` separadas en todas las consultas y claves de deduplicación. Fixture local versión 1, máximo 18 lecturas/día.
- Días y presentación en America/Santiago; almacenamiento en UTC. Se rechazan días futuros.
- Máximo 2000 puntos por consulta al proveedor, 10000 lecturas y 1000 importaciones por círculo. La repetición con otro `client_id` tampoco duplica muestras. Las muestras modificadas se rechazan y requieren revisión; no se sobrescribe historia silenciosamente.
- Lecturas numéricas finitas; se validan fechas, alineación de arrays y duraciones. Los límites numéricos son de formato, **no umbrales clínicos**.
- Transacción y bloqueo PostgreSQL por paciente. Una importación Spike puede mantener ese bloqueo hasta 30 s; suficiente para el piloto, pendiente una cola para mayor concurrencia. Rate limiting en memoria: misma limitación de un proceso que el backend actual.
- Sin push, BLE, batería, monitoreo continuo, diagnósticos, semáforo clínico ni integración de estas lecturas con el asistente IA. Los pasos corresponden a intervalos; no se calcula un total diario mezclando agregaciones.

## Configuración sin costo

`WEARABLE_SIMULATION_ENABLED=true` permite activar voluntariamente datos ficticios. Cada círculo comienza desactivado. `WEARABLE_SPIKE_ENABLED=false` impide llamadas a Spike.

La página pública de Spike consultada el 17/10/2026 publica Sandbox desde US$450/mes: https://www.spikeapi.com/pricing . No se asume un plan gratuito. Sin acceso gratuito/académico ya confirmado, **no crear ni contratar un plan para esta entrega**.

Si la empresa/universidad obtiene acceso autorizado sin costo: configurar del lado del servidor `SPIKE_APPLICATION_ID` (entero positivo), `SPIKE_HMAC_KEY` (secreto) y habilitar Spike solo después de completar la autorización del dispositivo. El conector usa `/v3/auth/hmac` y `/v3/queries/timeseries`. Nunca colocar claves en frontend, capturas o Git. La interfaz no implementa todavía el alta OAuth/SDK del dispositivo; habilitar variables por sí solo no vincula un reloj.

Fuentes oficiales del contrato: https://docs.spikeapi.com/api-docs/authentication , https://docs.spikeapi.com/api-reference/query-timeseries , https://docs.spikeapi.com/technical-references/metrics_matrix y https://docs.spikeapi.com/api-reference/openapi.json . El esquema OpenAPI declara `values` como objetos, mientras el ejemplo de series presenta números. Este adaptador acepta el formato numérico ilustrado y rechaza otros formatos: validar una respuesta real antes de habilitarlo para usuarios.

## Reproducción de pruebas

Usar `requirements-test.txt` y variables exclusivamente ficticias: `DATABASE_URL=postgresql+asyncpg://test:test@127.0.0.1:5432/agecare_test`, `DATABASE_SSL=false`, `JWT_SECRET` de prueba con al menos 32 caracteres, `EMAIL_ENABLED=false`, `AI_ENABLED=false`.

`python -m unittest discover -s tests -v` ejecuta pruebas con SQLite efímero y proveedor HTTP sustituido; no conecta esa URL PostgreSQL. `python -m alembic upgrade head --sql` genera el DDL PostgreSQL sin ejecutarlo.

QA de navegador con API/base efímeras: `AGECARE_EPHEMERAL_QA=1 python scripts/qa_wearable_server.py`; en frontend, ejecutar `demo-web/scripts/qa-wearable.cjs` con Playwright y `QA_OUTPUT_DIR` fuera del repositorio. Este servidor solo escucha en localhost y contiene exclusivamente identidades de prueba. No desplegarlo.

Docker backend/PostgreSQL: ver `DOCKER_LOCAL.md`. Docker no está instalado en el entorno de revisión; construcción y arranque sin verificar. SQLite y SQL offline no prueban la migración ejecutada ni los bloqueos concurrentes en PostgreSQL. Antes de producción: migración en PostgreSQL aislado, validación de concurrencia y Preview del frontend sobre backend actualizado.
