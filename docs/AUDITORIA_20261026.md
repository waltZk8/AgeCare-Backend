# Correcciones de la auditoría de 26/10/2026

Una cuenta por navegador: refresh en cookie HttpOnly, acceso en memoria y contexto esperado de usuario/familia de sesión. El servidor rechaza una cookie que cambió de identidad; logout revoca la familia del Bearer capturado y conserva una cookie de otra familia. Login sustituye la sesión previa del mismo navegador. El cliente sincroniza la salida/cambio y descarta operaciones anteriores, sin persistir tokens en almacenamiento web.

## Contratos incorporados

- `GET /auth/session`: identificadores de continuidad de la cookie, sin tokens. Refresh por cookie requiere `expected_user_id` y `expected_session_id`. El refresh explícito del cliente nativo conserva su contrato. Los clientes web anteriores deben volver a iniciar sesión al publicarse esta versión.
- Fichas: `PATCH /patients/{id}`, `POST .../archive`, `POST .../restore`, cuerpo con `version`. Solo familiar responsable. Archivo conserva historial, impide acceso mediante los módulos activos y vence invitaciones pendientes. `GET /patients?archived=true` lista las archivadas propias. No hay borrado definitivo.
- Invitaciones: lista privada del responsable, `POST /invitations/preview` vinculado a correo confirmado, persona y rol. Aceptación admite `expected_patient_id`. El estado `sent` significa aceptación por el proveedor, no recepción en bandeja.
- Consultas: POST repetido con texto nuevo guarda ese texto en el hilo abierto; misma clave/contenido no duplica. Hilo cerrado requiere reapertura explícita de Familia; no cambia membresías ni realiza pagos. Historia incluye actor y participantes para validar contexto en el cliente.
- `POST /patients/{id}/messages/attachments`: foto hasta 2 MB o audio hasta 3 MB/60 s. Imagen se vuelve a codificar sin metadatos. PyAV valida y normaliza audio a MP3 mono. Solo integrantes con permiso; Médico puede leer audio y texto, no fotos ni enviar mensajes. Lectura privada sin caché. Archivos del chat no alimentan automáticamente galería ni IA.

Cuotas del piloto: 100 adjuntos y 15 MB por círculo; 50 MB globales de adjuntos de chat. Son límites operativos, no una solución de almacenamiento masivo. Concurrencia limitada para la normalización. Envíos con client_id permiten recuperar respuestas perdidas sin duplicar contenido. La migración `auditoria_20261026` es aditiva; retrocederla elimina las nuevas columnas/adjuntos y exige respaldo y decisión explícita.

## Validación reproducible

`python -m unittest discover -s tests -v` con `requirements-test.txt` y variables de prueba. Las pruebas de flujos/sesiones en navegador y el servidor local aislado están en `AgeCare-Frontend/qa-auditoria/README.md`. Se validó upgrade/downgrade/upgrade en PostgreSQL 18 local. Las pruebas no acreditan por sí solas todos los dispositivos, recepción de correo ni resistencia a ataques de carga. El limitador de peticiones permanece en memoria por instancia; antes de escalar a varias réplicas debe compartirse su estado.
