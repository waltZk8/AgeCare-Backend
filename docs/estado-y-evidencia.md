# Estado y evidencia del backend

**Actualización 26/10/2026:** la entrega de [correcciones de producto](correcciones-20261026.md) actualiza permisos, sesiones, invitaciones, archivos y avisos. El resto de esta página conserva el corte histórico del 17/10.

Corte documental: 17 de octubre de 2026. Publicación registrada hasta el PR #9; la revisión documental no ejecuta nuevas pruebas funcionales ni certifica disponibilidad permanente de servicios externos.

## Incorporado en la línea publicada

| Módulo | Entrega | Alcance |
|---|---|---|
| Acceso y fichas | PR #1–#4 | Registro, login, listado por membresía, ficha y asistente inicial |
| Círculo y correo | [PR #5](https://github.com/waltZk8/AgeCare-Backend/pull/5), [ajuste #6](https://github.com/waltZk8/AgeCare-Backend/pull/6) | Perfiles declarados, confirmación, invitaciones y chat |
| Fotos y controles | [PR #7](https://github.com/waltZk8/AgeCare-Backend/pull/7) | Galería privada y controles con fecha/notas |
| Marketplace | [PR #8](https://github.com/waltZk8/AgeCare-Backend/pull/8) | Perfil voluntario, catálogo y consultas privadas |
| Rutina | [PR #9](https://github.com/waltZk8/AgeCare-Backend/pull/9) | Actividades por fecha/hora de Santiago y cumplimiento compartido |

El registro de entrega del 15/10 documentó Render Live, migraciones aplicadas y rutas disponibles. Los recorridos autenticados de los incrementos se comprobaron localmente con API/base efímeras; recepción y confirmación del correo fueron comprobadas por el usuario. Esa evidencia no acredita una validación integral con todas las cuentas en producción.

## Pruebas registradas

Última batería de la línea publicada registrada: **61/61 pruebas Python**, con el incremento de rutina del 15/10. El código está en [tests](../tests/); cada módulo documenta sus casos y límites. Las cifras 42, 48 y 54 de entregas anteriores corresponden a sus revisiones, no al total actual.

La base de esos tests es SQLite efímero. Se comprueban permisos, validación, reintentos, persistencia y manejo de errores; las pruebas de proveedores usan sustitutos HTTP. SQLite no demuestra bloqueos concurrentes ni migraciones ejecutadas en PostgreSQL. Un `/ready` con respuesta 200 comprueba conectividad de base, no todos los recorridos de la aplicación.

## Borrador separado de la publicación

[PR #10](https://github.com/waltZk8/AgeCare-Backend/pull/10): simulación persistente de pulsera y conector Spike desactivado, además de Docker para API/base. Su rama registró 73 pruebas Python, incluidas 12 nuevas; ese número no debe atribuirse a main. Migración PostgreSQL, ejecución Docker y conexión real a Spike siguen pendientes. La prueba de migración quedó pospuesta por decisión del usuario.

## Pendiente del producto

- Medicación, administración y recordatorios automáticos conectados.
- Avisos, push y respuesta real a emergencias.
- Recuperación de contraseña y refresh/logout con rotación/revocación persistente.
- Validación profesional, moderación y reapertura de consultas cerradas.
- Política de consentimiento, retención y auditoría antes de datos sensibles reales.
- Pruebas de concurrencia en PostgreSQL, dispositivos físicos y entrega Android.

Los juegos, chistes y voz local son funciones del frontend, no servicios de este backend.
