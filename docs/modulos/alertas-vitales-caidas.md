# I — alertas de vitales y caídas

La infraestructura es la de G: `dose_alerts`, capacidades, Avisos y `notify_members`. `kind` distingue `dose`, `vital` y `fall`; se mantienen las rutas de G. No hay otro scheduler. No se consulta Spike ni se valida un dispositivo real.

## Umbrales

Por defecto se admite pulso en reposo de 60 a 100 bpm y saturación de 95 a 100 %. Una lectura inferior al mínimo o superior al máximo genera una alerta; los límites exactos están dentro del rango. Pasos no tiene umbral: no es un signo vital equivalente a pulso/saturación. No se inventan presión arterial ni otras mediciones que el adaptador no admite.

Son valores iniciales de demostración, pendientes de validación por la especialista y adaptación a cada persona; no son una prescripción ni una regla de diagnóstico. Referencias generales consultadas: [American Heart Association sobre pulso en reposo](https://www.heart.org/en/healthy-living/exercise-and-physical-activity/fitness-basics/target-heart-rates) y [NHS sobre oximetría domiciliaria en su contexto COVID](https://www.england.nhs.uk/coronavirus/documents/covid-19-standard-operating-procedure-covid-oximetry-home/). Ese protocolo contextual no se adopta como protocolo clínico de AgeCare. Los umbrales de la app son una decisión técnica conservadora de aviso temprano, con una sola categoría de revisión para vitales, no un triaje. No se asigna un estado clínico por la mera ausencia de alertas.

`GET /api/v1/patients/{id}/vital-thresholds` permite consultar a familia, cuidadora y médico del círculo. `PUT` con `heart_min`, `heart_max`, `spo2_min`, `spo2_max` solo permite editar a cuidadora o médico; exige mínimos menores que máximos y números finitos (pulso 20–300, saturación 50–100). La configuración se guarda por paciente con autor y fecha, no globalmente. No se reevalúa ni se borra el historial al cambiar umbrales.

`POST /api/v1/patients/{id}/vitals/batch` conserva el simulador y añade `source: manual`. Mantiene los roles de ingesta existentes (familia, cuidadora y adulto mayor), independientes del permiso de administrar alertas. Cada lectura nueva fuera de rango genera su alerta en la misma transacción; repetir lectura/instante no duplica. Se normaliza a UTC antes de buscar y persistir. No se generan alertas nuevas por las lecturas que llega a guardar Spike: ese camino no forma parte de I.

`CLINICAL_ALERTS_ENABLED=true` habilita por defecto la creación de alertas de I; `false` permite almacenar lecturas sin crear nuevas alertas de vitales y rechaza nuevos eventos de caída. Las alertas ya existentes siguen consultables. El despacho genérico reutiliza el job de G, controlado por `DOSE_ALERTS_ENABLED`; también se solicita en segundo plano después de una ingesta que creó alertas. Las lecturas normales, los pasos y los duplicados no solicitan ese despacho. No se agrega otro bucle. Cada lectura tiene una única alerta por restricción de base, incluso si se repite el envío.

## Caída simulada y acción inmediata

`POST /api/v1/patients/{id}/fall-events` exige sesión y rol familia/cuidadora/médico del círculo, `client_id` UUID, `measured_at` con huso y `source: simulator|wearable`. Requiere también `WEARABLE_SIMULATOR_ENABLED=true`. Declarar `wearable` **no conecta ni acredita hardware**: la respuesta y la interfaz siguen indicando `simulation: true` y `clinical_verified: false`.

La clave por círculo/evento evita duplicados aunque reintente otro integrante; reutilizarla con otra fecha/procedencia responde 409. La transacción crea una alerta de G y un `HelpAlert`. Reutiliza entrega crítica y canal de ayuda, con texto que dice SIMULACIÓN, y el sonido existente con su indicador de prueba. No incluye valores clínicos. La aceptación por el proveedor no prueba recepción o sonido en el teléfono.

En Salud → Alertas y relevo → Alertas de cuidado, «Voy a atender · simulación» abre `/help/respond/{help_id}`. Se conserva la ventana de respuesta del pedido de ayuda (15 minutos desde el envío aceptado o creación). Después sigue disponible «Registrar revisión de la alerta», para que un vencimiento no borre ni deje sin cierre el rastro. Ambos caminos sincronizan atención y autoría entre ayuda y alerta, y bloquean ayuda antes de alerta. El intento de enviar ayuda tiene límite total de 20 segundos y los proveedores conservan sus límites internos; si falla, queda el aviso persistente. No se afirma entrega de urgencia garantizada.

La familia consulta/atiende pero no modifica umbrales; el adulto mayor no administra estas alertas. Se conservan los permisos/consentimiento existentes para recibir el sonido de ayuda, incluido el opt-in del médico, aunque ese médico pueda consultar y atender desde la app. Los avisos genéricos de G llegan según sus capacidades. Ninguna notificación contiene nombre del medicamento, cifras de signos vitales ni diagnósticos.

## Migración y verificación

`vital_alerts_20261209` sigue a `care_notes_20261208`. Añade umbrales, fuentes de alerta y referencias únicas; amplía la restricción existente de procedencia para admitir `manual`. No modifica la migración histórica de Spike ni borra filas. La bajada se rechaza si existen alertas nuevas, umbrales o lecturas manuales que perderían representación; no convierte una lectura manual en simulada.

Las pruebas y los límites reales de PostgreSQL, FCM y dispositivo figuran en `codigo/INFORME_ENTREGA_I.md`. La verificación local no acredita concurrencia PostgreSQL ni comportamiento con pantalla apagada.

Para un despliegue posterior, aplicar primero las migraciones y coordinar la actualización de los clientes que interpreten los tipos nuevos de alerta. Si aún hay clientes anteriores a I, mantener desactivada la creación nueva con `CLINICAL_ALERTS_ENABLED=false` hasta validar esa actualización; el flag no elimina historial ya creado. En esta sesión no se realizó ese despliegue ni se certificó compatibilidad con APK anteriores.
