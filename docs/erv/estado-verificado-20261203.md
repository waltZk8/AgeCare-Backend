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

Planilla con fórmulas: [`AgeCare_ERV_exante.xlsx`](AgeCare_ERV_exante.xlsx) (hojas Resumen, Caso pesimista, Caso normal, Caso optimista, Inversión y Supuestos). Horizonte de 5 años, tasa de descuento de 12 %, montos en pesos chilenos. Reemplaza la evaluación exploratoria del 05/11/2026 que figura en `estado-verificado-20261105.md`. Los montos son **supuestos del equipo**, salvo los precios del plan premium, confirmados por el cliente. No son cotizaciones ni resultados reales.

**CAPEX (inversión inicial): $27.801.125**

| Ítem | Monto |
|---|---:|
| Desarrollo (app, refuerzo de la app, servidor y base de datos, web de administración, QA; 2,5 meses) | $19.250.000 |
| Equipos y dispositivos de prueba | $1.500.000 |
| Asesoría legal en datos de salud | $1.500.000 |
| Marketing de lanzamiento | $3.000.000 |
| Cuenta de desarrollador de Google Play (USD 25) | $23.750 |
| Subtotal | $25.273.750 |
| Imprevistos (10 %) | $2.527.375 |

**OPEX anual: $21.694.050 de costos fijos** (mantención $900.000/mes, soporte del panel $400.000/mes, marketing continuo $300.000/mes, infraestructura $150.000/mes, otros servicios $50.000/mes y cuenta de Apple por USD 99 al año) **más $500 al mes por suscriptor** de costo variable (nube, IA y avisos). A esto se suman la comisión de las tiendas (15 %), el impuesto de primera categoría (25 %, con arrastre de pérdidas) y la amortización lineal del desarrollo en 5 años.

**Ingresos:** plan premium a $2.990 al mes o $29.900 al año; se supone que 30 % de los suscriptores elige el plan anual.

| Escenario | Suscriptores premium año 1 / año 5 | VAN (12 %) | TIR | Período de recuperación |
|---|---:|---:|---:|---|
| Pesimista | 350 / 1.750 | −$25.583.060 | −9,7 % | No se recupera en 5 años |
| **Normal** | 500 / 2.500 | **$3.672.556** | **14,8 %** | **4,04 años** |
| Optimista | 650 / 3.250 | $30.069.957 | 33,2 % | 3,18 años |

El escenario normal tiene VAN positivo y TIR sobre la tasa de descuento, y el optimista es claramente rentable. El pesimista no recupera la inversión. **El resultado depende de alcanzar cientos de suscriptores premium desde el primer año**, cifra que es un supuesto del equipo sin estudio de mercado. El modelo no incluye deserción de suscriptores, inflación ni capital de trabajo, y los sueldos de desarrollo son supuestos. Los VAN de la planilla se calcularon con la fórmula `=B25+NPV(tasa; flujos)` y coinciden con un recálculo independiente.
**Hypercare propuesto tras la entrega del 10/12/2026:** primera semana con revisión diaria de errores del servidor y del reenvío a la consola; segunda a cuarta semana con revisión semanal; canal de reporte con número de prueba, marca y modelo del teléfono; corrección de fallos críticos con aprobación previa; registro de cada cambio publicado.

## 7. Límites que deben conservarse en la presentación

- No afirmar un avance auditado: el 90 % es una estimación técnica del equipo.
- No presentar como validado lo que solo pasó pruebas automáticas.
- No afirmar ausencia total de defectos ni cumplimiento legal; los datos de salud exigen definir consentimiento, finalidad, retención y acceso antes de usar datos reales.
- Los montos del ERV son supuestos hasta contar con horas reales y cotizaciones.
