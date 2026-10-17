# Marketplace Familia–Cuidador

**Estado:** publicado mediante Backend #8 y Frontend #5; incorporación del cuidador completada en Frontend #6. La sección de despliegue describe el orden para posteriores cambios. [Índice](../README.md) · [Estado y evidencia](../estado-y-evidencia.md).

## Comportamiento

Una cuenta Cuidador puede guardar un perfil y elegir explícitamente publicarlo. Requiere correo confirmado para publicar. Familia autenticada consulta el catálogo y busca por zona o servicio; no recibe correo, teléfono, pacientes ni membresías. Los nombres, experiencia, servicios y disponibilidad son declaraciones del autor, sin acreditación ni calificaciones inventadas.

Familia con correo confirmado inicia una consulta privada dirigida a un perfil publicado. Solo Familia y el Cuidador destinatario acceden a su historial. El primer mensaje del cuidador cambia Pendiente a Respondida. Familia puede aceptar después de la respuesta; cualquiera de los participantes puede descartar una consulta abierta. Aceptada y Descartada cierran la conversación y conservan lectura. Aceptar no crea membresías, pagos ni contratos. La invitación al círculo sigue siendo un proceso separado del responsable.

Una pareja Familia–Cuidador tiene una conversación en este piloto. Repetir el alta abre esa conversación sin duplicar el primer mensaje; no reabre conversaciones cerradas. Reapertura y varias solicitudes por pareja quedan fuera de este incremento.

## API y persistencia

- GET/PUT `/api/v1/marketplace/profile`: perfil propio Cuidador. Versión 0 al crear; versión actual para actualizar. La cuenta del token determina el propietario.
- GET `/caregivers?q=&page=`: catálogo para Familia, 20 por página.
- POST `/inquiries`: caregiver_id, text, client_id UUID; 201 al crear, 200 con existing=true si ya existe la pareja.
- GET `/inquiries?page=`: bandeja privada, 20 por página.
- GET `/inquiries/{id}/messages?page=`: 30 mensajes, más recientes por defecto, ordenados para lectura.
- POST `/inquiries/{id}/messages`: text y client_id UUID. Una repetición idéntica conserva el mensaje; reutilizar la clave con otro contenido/hilo responde 409.
- PATCH `/inquiries/{id}`: status accepted/discarded y versión. Rechaza cambios obsoletos y transiciones inválidas.

Todas las rutas requieren autenticación y perfil de cuenta Familia o Cuidador, independiente del rol que tenga esa cuenta en una ficha concreta. IDs ajenos responden 404. Las respuestas privadas declaran no-store. Publicación, envío y cambios de estado requieren correo confirmado. Se permite retirar un perfil conservando las conversaciones previas.

Migración aditiva `marketplace_20261015`, posterior a `shared_care_20261014`: caregiver_listings, care_inquiries, inquiry_messages, índices y restricciones de unicidad. No elimina ni cambia pacientes, fotos, controles o correos. No requiere variables ni servicios nuevos.

Límites piloto: 50 conversaciones iniciadas por Familia, 300 mensajes por conversación; paginación acotada y límites por IP/proceso existentes. La fila de usuario serializa creación y claves de reintento; la consulta se bloquea para mensajes/cambios de estado y la versión detecta vistas obsoletas. No hay WebSocket, notificaciones externas, verificación profesional, moderación administrativa ni reapertura de consultas cerradas. Antes de ampliar uso, revisar límites por cuenta/distribuidos y política de moderación/retención.

## Evidencia y despliegue

54/54 tests Python: seis nuevos recorridos de publicación/retirada, roles, IDOR, reintentos, transiciones, versiones y persistencia sin membresía clínica. SQLite efímera con claves foráneas; no prueba concurrencia PostgreSQL. Migración compilada a SQL PostgreSQL offline. No hay PostgreSQL/Docker local disponible.

QA de navegador local con API/base efímeras reales: Familia, Cuidador A y Cuidador B; alta, publicación, consulta/respuesta, aceptación cancelada y confirmada, retirada de perfil, aislamiento de tercera cuenta y reingreso. Correo sustituido, sin envíos externos ni IA.

Publicar primero este backend; comprobar el despliegue y que OpenAPI incluya /marketplace. Después publicar frontend. En Render se conserva el Start Command que aplica `alembic upgrade head` antes de Uvicorn. Una migración fallida debe detener el despliegue; no borrar tablas ni deshacer la base a ciegas.
