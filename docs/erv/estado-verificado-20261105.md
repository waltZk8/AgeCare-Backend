# AgeCare: evidencia y estado al 05/11/2026

## Artefactos y entorno

| Artefacto | Evidencia | Alcance |
|---|---|---|
| Web conectada | 73 pruebas Node aprobadas el 05/11 | Cliente, acceso, contratos, fechas y aislamiento de contexto |
| Backend de esta entrega | 100 pruebas aprobadas el 05/11 | Regresión automatizada aislada, no auditoría de seguridad completa |
| Flujo web–API–PostgreSQL | Revisión manual del 05/11 | Familia crea plan, Cuidador registra omisión, Adulto mayor consulta sin editar y otro círculo obtiene listas vacías |
| Adaptación web | 375×812 y 1024×768 | Sin desbordamiento horizontal en los recorridos revisados, no certificación completa de accesibilidad |
| Android local | Informe UX del 04/11: 65 pruebas Flutter | APK debug preparada. No equivale a instalación física ni a publicación de Android |
| Presentación | https://www.canva.com/design/DAHZ6M511Og/SQFB5TdbNUSb04G1OiV31Q/edit | Capturas auténticas de repositorios y estados separados de las proyecciones |

## Funciones trasladadas a web

Medicación conectada: planes con horarios y días, edición y suspensión por Familia/Médico según permiso del servidor. Cuidador registra administración u omisión con motivo. El historial no se sobrescribe. La API impide confirmar tomas futuras y controla versiones e idempotencia.

Lecturas del prototipo: consulta por círculo y origen visible. El simulador solo admite muestras marcadas como simuladas y depende de habilitación explícita del servidor. La entrega no habilita por defecto el simulador en producción, no conecta Spike y no calcula semáforos ni diagnósticos.

La galería usa los permisos del servidor para Familia/Cuidador. Al archivar una ficha, la web invalida y limpia el contexto antes de esperar la nueva lista. El módulo nuevo descarta respuestas de otra cuenta, ficha o generación de pantalla. Paleta de acciones índigo coherente con Android.

## Límites que deben conservarse en la presentación

- Los recordatorios nativos Android no son equivalentes a alarmas web con el navegador cerrado. La web conserva su sistema de avisos y no promete alarmas críticas.
- El horizonte de medicación del piloto es de 14 días. La operación prolongada exige ejecutar y supervisar el job idempotente de generación. Esta entrega no contrata un cron de pago.
- Recuperación de contraseña, evaluación clínica, dispositivos físicos, iOS, calidad del asistente y carga/p95 no quedan acreditados por estas pruebas.
- No afirmar un 100% de ausencia de defectos o de cumplimiento legal. La información de salud exige revisión de consentimiento, finalidad, permisos y retención.
- La cobertura 76,20% y complejidad máxima 14 del 17/10 son históricas; no describen la regresión actual. No sumar las 62 pruebas Flutter anteriores a las 65 que las incluyen.

## Evaluación económica exploratoria

Precios propuestos: $2.990 CLP/mes y $29.900/año, descuento 16,67%. CAPEX económico supuesto $6 M (300 h×$20.000), OPEX sin cotizar $200.000/mes, mezcla 50% mensual/anual, 3 años y tasa 12%. Precios finales con IVA 19% si corresponde al régimen y comisión hipotética 3% del bruto. La visión social no acredita por sí sola una exención. Fuente tributaria: https://www.sii.cl/destacados/iva_prestacion_servicios/ . Validar con contador antes de cobrar.

Aporte anual por familia = (0,5×12×2990 + 0,5×29900)/1,19 − 32890×0,03 = $26.651,955. Flujo anual = familias×aporte − $2.400.000. Inversión en año 0 y flujos al cierre de cada año.

| Familias estables desde año 1 | Flujo anual aproximado | VAN 3 años, 12% |
|---:|---:|---:|
| 80 | −$267.844 | −$6.643.315 |
| 200 | $2.930.391 | $1.038.305 |
| 350 | $6.928.184 | $10.640.330 |

Equilibrio operativo: 91 familias. VAN no negativo: 184. Con 200: TIR 21,83%, B/C 1,088 y recuperación simple 2,05 años. Excluye impuesto a la renta, CAC, deserción, adopción gradual, inflación y capital de trabajo. Costos e ingresos no son resultados reales. El propósito es autosostenibilidad; el excedente se propone para mantenimiento, reservas y acceso social. No se activan cobros ni se contratan servicios.
