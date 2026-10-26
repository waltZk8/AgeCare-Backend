# Correcciones de producto — 26 de octubre de 2026

Origen: revisión del video de 9 min 58 s y autorización del responsable. Esta entrega no incorpora los borradores de pulsera/Spike ni cambia proveedores o planes.

## Qué cambia

- Permisos por membresía en API y menú: médico con chat solo lectura, sin galería/juegos/rutina; adulto con ficha propia y rutina/fotos autorizadas. Familia y cuidador administran actividades según pertenencia al círculo.
- Primera incorporación explícita: confirmar correo, crear ficha e invitar. Cuenta y persona atendida se explican por separado. Invitaciones ligadas a correo y perfil; se impide vincular otra identidad adulta sin revisión.
- Invitación por Brevo y enlace de fragmento copiable, con caducidad y uso único. `sent` significa aceptación del proveedor, no acredita recepción en bandeja. No se reduce entropía del token.
- Rutina se actualiza al recuperar foco/conexión. Consultas de agenda y fechas usan registros y horario de Santiago; el modelo no inventa si hay actividades. Próximo control toma la fecha futura más cercana, incluso con más de 20 controles.
- Refresh de uso único, familia revocable, revocación por reutilización, cookie HttpOnly y acceso en memoria. Logout elimina avisos del dispositivo asociados. La duración máxima de la familia es 30 días; no se prolonga indefinidamente.
- Nombre editable. Avatar y documento profesional de hasta 2 MB; imágenes normalizadas y PDF de hasta 10 páginas reescrito sin anotaciones/acciones de página. Compartir certificado exige consentimiento y perfil publicado. Documento adjunto no equivale a acreditación ni a análisis antivirus.
- Bandeja privada de avisos; lectura persistida, sonido opcional mientras la app está abierta y Web Push voluntario. Push genérico sin nombres ni datos de salud. Eventos enviados después de guardar; no es una alarma médica ni un servicio de emergencia. No hay programador de alarmas con la app cerrada.
- Asistente en panel superpuesto, respuesta asociada a la pregunta y texto seguro. Permanece NVIDIA para consultas libres autorizadas. No realiza diagnósticos ni cambia registros.
- Juegos con cambio de fotografías locales CC0, rompecabezas de 4/9 piezas, figuras de puntos y cambios de objetos/formas, además del color. Créditos actualizados.

## Compatibilidad y validación

Pruebas nuevas cubren dos familias independientes, cuatro perfiles, acceso indebido directo, invitación por destinatario, refresh/reutilización, logout, fechas inválidas y controles futuros, archivos privados y aislamiento de avisos. Migración real PostgreSQL 18: upgrade, downgrade y upgrade sin tocar producción. Los recorridos de navegador usan PostgreSQL/JWT reales y datos ficticios; Brevo y generación libre de IA se simulan en QA. No se envían correos reales a terceros desde las pruebas.

Antes de liberar: ejecutar `python -m unittest discover -s tests -v` en backend con configuración local de pruebas y `node --test tests/*.test.mjs` en frontend/demo-web. Revisar capturas y recorridos, no solo el total de pruebas. Los registros de ejecución y capturas completos se conservan fuera del código en `implementacion-mejoras-20261026`.

## Publicación y reversión

1. Respaldo Neon previo a la migración: `snap-summer-unit-b4ial046`, rama production `br-wispy-bread-b4m37hw7` del proyecto agecare-desarrollo. No restaurar salvo necesidad: sobrescribe el estado posterior.
2. Revisar PR backend, aplicar main y comprobar Render live y `/ready`. Alembic agrega `product_20261026` después de `routine_20261015`: sesiones, archivos, lecturas y suscripciones; no borra datos previos.
3. Configurar las tres claves VAPID/activación en Render mediante variables privadas. Nunca guardar la clave privada en Git ni en frontend. Preservar variables existentes y plan gratuito.
4. Publicar frontend, esperar Vercel READY y comprobar el dominio público. Mantener protección de previews.
5. Si falla frontend, volver al despliegue anterior. La migración es aditiva y compatible con frontend previo. Para volver al backend anterior, conservar las tablas nuevas; no ejecutar downgrade con sesiones/documentos ya creados sin respaldo y evaluación.

## Límites y pendientes que siguen vigentes

- Confirmar recepción real de correos y notificaciones en Android/iOS físicos; la emulación no certifica dispositivos ni entrega del proveedor. iOS puede requerir instalación en pantalla de inicio.
- Medicación conectada, recuperación de contraseña, moderación/acreditación profesional, revocación de membresías y empaquetado nativo siguen pendientes.
- El piloto guarda archivos acotados en PostgreSQL. Para mayor volumen debe migrarse a almacenamiento de objetos, añadir escaneo y políticas de retención.
- Web Push de eventos es de mejor esfuerzo en el servicio actual; para entrega garantizada se requiere cola/outbox y reintentos. No se agrega infraestructura pagada en este cambio.
- El reinicio de cuentas fue autorizado y luego pospuesto para revisar fallos. No se ejecuta como parte de la migración de producto; preservar datos hasta terminar la corrección y la preparación del reinicio.
- No reutilizar cobertura ni métricas de Sonar anteriores como si midieran esta versión: deben recalcularse con los nuevos commits.
