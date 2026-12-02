# J — semáforo diario orientativo, regla versión 1

**Orientativo, sin validación clínica; no reemplaza atención médica.** La especialista debe validar esta fórmula antes de atribuirle valor clínico. No diagnostica, no estima probabilidades ni acredita que una dosis se administró. No usa IA, datos comerciales ni hardware nuevo.

## Fórmula completa

Para el paciente autorizado `p`, se toma la fecha civil de `America/Santiago` a partir de la hora UTC del servidor. El día es el intervalo semiabierto `[00:00 local de hoy, 00:00 local de mañana)` convertido a UTC; se respeta el cambio de horario. Se consultan en una sola sentencia:

- `D`: cantidad de alertas de G con `patient_id=p`, `kind=dose` y `attended_at IS NULL`.
- `V`: cantidad de alertas de I con `patient_id=p`, `kind=vital` y `attended_at IS NULL`.
- `F`: cantidad de alertas de I con `patient_id=p`, `kind=fall` y `attended_at IS NULL`.
- `N`: cantidad de notas H con `patient_id=p`, `kind=incident` y `occurred_at` dentro del día local. Las notas de relevo no cuentan.
- `M`: último check-in del día según `created_at DESC, message_id DESC`, o ausencia de check-in.

`D`, `V` y `F` incluyen alertas abiertas de días anteriores: no desaparecen a medianoche. D es un conteo de avisos de falta de confirmación **pendientes de revisión**, no de administraciones verificadas: si se registra después una toma pero no se atiende su alerta, esta sigue contando, coherentemente con G. No se modifica ningún estado desde este GET.

El estado se calcula con esta prioridad, exactamente:

```
si F > 0 o M == mal:                         ROJO
si no, y (D > 0 o V > 0 o N > 0
          o M == regular o M está ausente):  AMARILLO
si no (M == bien y D=V=F=N=0):               VERDE
```

No hay ponderaciones ni redondeos. Una caída abierta o un check-in «mal» prevalecen sobre las otras entradas. Una entrada «bien» no cancela una alerta abierta. Un día sin check-in nunca produce verde.

La respuesta incluye todos los motivos aplicables, en lenguaje simple, no solo el motivo de mayor prioridad. Los motivos no incluyen medicamentos, cifras clínicas ni diagnósticos. Verde indica únicamente que las entradas usadas por esta fórmula no activaron las otras reglas.

## Check-in existente y su procedencia

El flujo «¿Cómo me siento hoy?» prepara un mensaje que la persona envía al círculo. Se reutilizan esos mensajes, incluidos los anteriores a J. La vista derivada `daily_checkins` solo reconoce mensajes cuyo rol de autor guardado por el servidor sea `elder` y cuyo texto comience, sin distinguir mayúsculas, por uno de estos prefijos:

```
Hoy me siento bien.
Hoy me siento regular.
Hoy me siento mal.
```

El sufijo puede contener las notas de dolor/rigidez del flujo existente; no se interpreta ni puntúa ese sufijo. No se deduce ánimo de otros textos ni de mensajes de familiares que imiten el prefijo. Los mensajes ocultados por moderación no participan. Esto es autorreporte compartido mediante una convención textual, no una medición clínica ni una prueba de que se utilizó un botón concreto.

## API, migración y permisos

`GET /api/v1/patients/{id}/wellbeing`, para familia/cuidadora/médico con membresía activa del círculo, responde `patient_id`, `date`, `timezone`, `state=green|yellow|red`, `reasons`, `disclaimer`, `rule_version=1` e `inputs` con los cinco componentes. Usa `Cache-Control: private, no-store`. El adulto mayor no administra este indicador. Se comprueba el círculo antes de consultar los componentes. Un fallo de lectura no se transforma en verde ni en ceros parciales.

La migración aditiva `daily_wellbeing_20261210` sigue a `vital_alerts_20261209`. Crea únicamente la vista de proyección, no una copia editable de mensajes ni un job. El retroceso retira la vista y conserva todos los mensajes y sus registros de origen.

## App familiar

La tarjeta «Hoy · Bienestar orientativo» está en Inicio, para círculos donde la cuenta tiene un rol que permite consultar el indicador. Muestra color **y palabra**, motivos, fecha y advertencia clínica. Si hay varios pacientes en la página de círculos, se seleccionan en la tarjeta; la paginación existente del inicio permite recorrer los demás círculos. Cambiar paciente cambia la clave del proveedor y cancela la consulta anterior, evitando mezclar resultados. La selección no se conserva entre cuentas.

Se puede actualizar manualmente; se vuelve a consultar al retomar la app y al cambiar el día de Santiago usando el reloj ya existente (resolución de un minuto). No se añade otro temporizador ni tarea de servidor. El indicador es una consulta bajo demanda, no una monitorización continua de cambios mientras se permanece en la pantalla. La fecha visible identifica el día del resultado. Ante error se muestra estado no disponible con reintento, nunca verde por defecto.

Las fuentes I siguen siendo simuladas o manuales sin validación clínica. Que una simulación deje el semáforo rojo es una prueba funcional, no evidencia de una caída real. Las pruebas y limitaciones operativas están en `codigo/INFORME_ENTREGA_J.md`.
