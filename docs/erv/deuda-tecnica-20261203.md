# AgeCare · Deuda técnica estimada en horas-hombre (HH)

Estado al 3 de diciembre de 2026. **Es una estimación del equipo técnico, no una medición de una herramienta.** Método: se listan los pendientes técnicos conocidos (fuente: informe de brechas del 2 de diciembre y cobertura medida el 3 de diciembre) y se asigna a cada uno un esfuerzo en horas para una persona con conocimiento del código. Los valores se deben revisar con las horas reales del equipo.

## 1. Deuda de calidad del código (lo que ya existe y debe reforzarse)

| # | Pendiente | Evidencia | HH |
|---|---|---|---:|
| 1 | Prueba de concurrencia en PostgreSQL 16 real (hoy omitida porque las pruebas usan SQLite) | 1 prueba omitida (`test_spike.py`) | 3 |
| 2 | Pruebas para el módulo de programación de dosis, sin cobertura | `jobs/medication_schedule.py`: 0 % | 1 |
| 3 | Reforzar pruebas en los módulos con menor cobertura | `push.py` 72 %, `assistant_records.py` 72 %, `console_delivery.py` 76 %, `console_outbound.py` 78 % | 8 |
| 4 | Eliminar las 275 advertencias que emiten las pruebas del servidor | Salida de pytest | 4 |
| 5 | Ajustar el asistente de IA según el feedback del equipo | Informe de brechas, 5.3 | 12 |
| 6 | Aviso push propio para las notas de relevo | Informe de brechas, 5.3 | 6 |
| **Subtotal** | | | **34** |

## 2. Deuda de validación y entrega (no es programación nueva)

| # | Pendiente | HH |
|---|---|---:|
| 7 | Pruebas de la APK en teléfonos físicos de varias marcas y correcciones | 30 |
| 8 | iOS: configuración de Codemagic y TestFlight, y primera prueba | 16 |
| 9 | Compilación de producción firmada y custodia de la llave fuera del repositorio | 6 |
| 10 | Documento de traspaso a la empresa (cuentas, claves, despliegue y migración de la base) | 6 |
| **Subtotal** | | **58** |

## 3. Total

**92 HH** de deuda técnica estimada (34 de calidad + 58 de validación y entrega). Aproximadamente 2,3 semanas de una persona a jornada completa.

## 4. Lo que no se cuenta como deuda

Funciones que son decisión del propietario y no deuda: cobro y pasarela de pago, Director Musical, versión web, catálogo propio de artículos y validación clínica. Dependen de la empresa o de terceros (ver informe de brechas, sección 5.2).

## 5. Cobertura medida (el 3 de diciembre de 2026)

| Componente | Cobertura de líneas | Comando |
|---|---:|---|
| Servidor (paquete `app`) | **93 %** (7.384 líneas, 518 sin cubrir) | `python -m pytest --cov=app` (el mismo que ejecuta el CI) |
| App Flutter | **86 %** (14.314 líneas, 12.315 cubiertas); 912 pruebas aprobadas | `flutter test --coverage`. Solo 2 archivos quedan fuera del cálculo y no tienen líneas ejecutables (solo declaraciones `const`). Antes de este trabajo era 76 % |
| Combinado (servidor + app) | **≈ 88 %** (19.181 de 21.698 líneas) | Suma ponderada por líneas de las dos mediciones anteriores |
