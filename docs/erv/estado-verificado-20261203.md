# AgeCare: evidencia y estado verificado al 03/12/2026

Documento de respaldo para el hito final de Gestión y Control (GPI 2026-II). Reemplaza como estado vigente a `estado-verificado-20261105.md`, que se conserva como registro histórico. Todo lo que aquí se afirma se comprobó el 02/12/2026; lo que no se pudo comprobar se declara como límite.

## 1. Repositorios oficiales

| Repositorio | Contenido | Rama principal al 02/12/2026 |
|---|---|---|
| `AgeCare-Backend` | Servidor FastAPI, migraciones Alembic, pruebas, Dockerfile, integración continua, documentación del servidor | Último PR mezclado: #31 (CI y contenedor) |
| `AgeCare-Frontend` | App Flutter (Android listo; iOS sin validar), pruebas, integración continua, documentación de la app | PR #24 (CI) y #25 (cobertura) |

Los cambios del 02/12 y 03/12 (entregas F a M del servidor, límite de antigüedad de alertas, toda la app, CI y contenedor) están mezclados en `main` de ambos repositorios mediante pull request. Ninguno contiene claves, tokens ni `google-services.json`.

## 2. Entorno desplegado (Staging)

AgeCare tiene un entorno Staging propio, separado de producción: contenedor Docker, base de datos propia y despliegue automático desde `main`. No hay usuarios reales y todos los datos son de prueba.

| Elemento | Detalle |
|---|---|
| Servidor (Staging) | Servicio `AgeCare-Staging-Docker` en Render, **contenedor Docker** construido con el `Dockerfile` del repositorio; URL `https://agecare-staging-docker.onrender.com` |
| Base de datos (Staging) | Rama `staging` del proyecto de Neon, copia independiente de la de producción; migración vigente `caregiver_plan_20261213`, una sola cabeza |
| Comprobación | `GET /health` responde 200 con `"environment":"staging"`; `GET /ready` responde 200; el contenedor ejecuta `alembic upgrade head` al iniciar |
| Despliegue | Automático al mezclar en `main`; verificado «live» el 03/12/2026 con el commit `1448aad` |
| Integración continua | GitHub Actions en ambos repositorios (ver sección 4) |
| Cliente móvil | APK de depuración `AgeCare-STAGING-DOCKER` que apunta a Staging |
| Producción | `AgeCare-Backend` (`https://agecare-backend-vhog.onrender.com`) sobre la rama principal de Neon, separada de Staging |

## 3. Cómo compilar y reproducir

**Servidor** (Python 3.12, desde `backend`):

```bash
pip install -r requirements.txt
python -m alembic upgrade head
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

**Servidor en contenedor** (como corre en Staging; el puerto lo entrega la plataforma en `PORT`):

```bash
docker build -t agecare-backend .
docker run --rm -p 8000:8000 -e DATABASE_URL=... -e JWT_SECRET=... -e DATABASE_SSL=true agecare-backend
```

La imagen usa Python 3.12, un usuario sin privilegios, ejecuta las migraciones al iniciar y no contiene claves.

Variables mínimas: `DATABASE_URL` (PostgreSQL con driver asyncpg), `JWT_SECRET`, `DATABASE_SSL`, `ENVIRONMENT` (`staging` o `production`). Las claves reales (Firebase, correo, IA) se configuran solo como variables de entorno del servicio; no están en el repositorio. `render.yaml` describe el servicio.

**Pruebas del servidor** (usan SQLite, no requieren base externa):

```bash
python -m pytest -q -p no:cacheprovider
```

**App** (Flutter, desde `frontend`):

```bash
flutter pub get
flutter analyze
flutter test
flutter build apk --debug --split-per-abi --dart-define=API_BASE_URL=https://agecare-staging-docker.onrender.com
```

La dirección del servidor se define al compilar con `API_BASE_URL`; sin ese parámetro la app apunta a producción.

El archivo `google-services.json` de Firebase no se versiona por ser una credencial del proyecto; se entrega por canal privado.

## 4. Pruebas ejecutadas el 02/12/2026

| Componente | Resultado | Alcance |
|---|---|---|
| Servidor | **457 pruebas aprobadas, 1 omitida**, 138 subpruebas aprobadas | Suite completa con la configuración por defecto |
| App | **912 pruebas aprobadas**; `flutter analyze` sin observaciones | Suite completa de widgets y lógica |
| Migraciones | Aplicadas en una copia de producción en Neon antes de publicar | PostgreSQL real |

**Cobertura de líneas, medida el 03/12/2026:**

| Componente | Cobertura | Comando |
|---|---:|---|
| Servidor (paquete `app`) | **93 %** (7.384 líneas, 518 sin cubrir) | `python -m pytest --cov=app` |
| App Flutter | **86 %** (14.314 líneas, 12.315 cubiertas) | `flutter test --coverage` |
| Total del producto | **≈ 88 %** | Suma ponderada por líneas |

Ambos CI publican el porcentaje en el resumen de cada ejecución. En la app, `flutter test --coverage` solo cuenta los archivos que alguna prueba carga; dos archivos quedan fuera y no tienen líneas ejecutables (solo declaraciones `const`).

**Integración continua (GitHub Actions):** servidor, con dos trabajos (pruebas con cobertura y verificación de una sola cabeza de migraciones; y construcción de la imagen Docker comprobando que la aplicación carga); app, con análisis estático y pruebas. Las ejecuciones registradas sobre `main` terminaron en verde el 03/12/2026; el resumen de cada una muestra el porcentaje de cobertura.

**La prueba omitida** requiere una base PostgreSQL 16 desechable y el entorno de pruebas usa SQLite; no es una brecha de seguridad. Lo que cubriría —la concurrencia real de PostgreSQL— no está verificado.

**No acreditado:** funcionamiento en teléfonos físicos de varios fabricantes, iOS, aviso push entre dos cuentas reales, prueba conjunta con la consola del Grupo 4 y carga/rendimiento. Las métricas de exactitud de modelos de IA (precisión, recall, F1) no aplican: el asistente usa un modelo de terceros, no uno entrenado por el equipo; se miden latencia y errores del asistente en Staging.

**Deuda técnica estimada:** 92 HH (34 de calidad de código y 58 de validación y entrega); ver `deuda-tecnica-20261203.md`. Es una estimación del equipo, no una medición de herramienta.

## 5. Funcionalidad entregada (resumen)

Cuatro perfiles con permisos por círculo; chat con texto, voz, foto, dictado y lectura en voz alta; medicamentos con alarma; lectura de recetas con la cámara (en el teléfono); pedido de ayuda con llamada al marcador; alertas de dosis, de signos vitales y de caída simulada; incidentes y relevo de turno; semáforo diario; fotos con presentación y corazones; vitrina de cuidadoras con reseñas; plan gratis/premium sin cobro; entretenimiento; integración con la consola con reenvío.

Rótulos que se mantienen: la caída y los signos del reloj son una **simulación**; el semáforo, los umbrales y la lectura de recetas son **orientativos, sin validación clínica**; el plan premium existe **sin cobro**.

## 6. Evaluación económica ex-ante (ERV)

Planilla con fórmulas: [`AgeCare_ERV_exante.xlsx`](AgeCare_ERV_exante.xlsx) (hojas Supuestos, Flujos, Sensibilidad y CAPEX_OPEX; celdas amarillas editables). Los montos son **supuestos exploratorios**, no resultados reales ni cotizaciones.

| Concepto | Valor |
|---|---|
| CAPEX supuesto | $6.000.000 (300 h × $20.000) |
| OPEX supuesto | $2.400.000 al año ($200.000/mes, sin cotizar) |
| Precios propuestos (sin cobro activo) | $2.990/mes y $29.900/año; 50 % mensual |
| Horizonte y tasa | 3 años, 12 % |
| Aporte anual neto por familia | $26.652 (neto de IVA y comisión hipotética de 3 %) |

| Familias estables desde el año 1 | VAN (3 años, 12 %) | Observación |
|---:|---:|---|
| 80 | −$6.643.315 | Flujo anual negativo; sin TIR |
| 91 | −$5.939.167 | Equilibrio operativo (flujo anual ≥ 0) |
| 184 | $14.089 | VAN mínimo no negativo |
| 200 (base) | $1.038.305 | TIR 21,83 %; B/C 1,088; payback simple 2,05 años (24,6 meses) |
| 350 | $10.640.330 | Flujo anual $6.928.184 |

Con el escenario base, el VAN es positivo, la TIR supera el 12 % y el B/C supera 1,0. Es una condición ex-ante: depende de alcanzar unas 184 familias estables. Excluye impuesto a la renta, costo de adquisición, deserción, adopción gradual, inflación y capital de trabajo. Las horas de CAPEX son el supuesto del documento original y deben reemplazarse por las horas registradas del equipo. Validar IVA y comisión con un contador antes de cobrar. Fuente tributaria citada en el registro del 05/11/2026.

**Hypercare propuesto tras la entrega del 10/12/2026:** primera semana con revisión diaria de errores del servidor y del reenvío a la consola; segunda a cuarta semana con revisión semanal; canal de reporte con número de prueba, marca y modelo del teléfono; corrección de fallos críticos con aprobación previa; registro de cada cambio publicado.

## 7. Límites que deben conservarse en la presentación

- No afirmar un avance auditado: el 90 % es una estimación técnica del equipo.
- No presentar como validado lo que solo pasó pruebas automáticas.
- No afirmar ausencia total de defectos ni cumplimiento legal; los datos de salud exigen definir consentimiento, finalidad, retención y acceso antes de usar datos reales.
- Los montos del ERV son supuestos hasta contar con horas reales y cotizaciones.
