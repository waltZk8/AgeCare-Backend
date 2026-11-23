# Vinculación de Adulto mayor mediante QR

## Contrato HTTP

Prefijo `/api/v1`. Las fechas se devuelven en UTC. Los endpoints de
administración del código requieren el Bearer del familiar dueño de la
ficha, validado por perfil, membresía, rol y propiedad. Fichas ajenas,
inexistentes o archivadas devuelven el mismo 404 `NOT_FOUND`.

### La tablet muestra el QR

| Método y ruta | Entrada | Respuesta exitosa |
|---|---|---|
| POST `/elder-pairings/device` | Pública, sin cuerpo | 201 con `qr_link`, `short_code`, `poll_token` y `expires_at`. |
| POST `/patients/{patient_id}/elder-pairings/claim` | Bearer del dueño y JSON con `claim_code` | 200 con `message`. Vincula la cuenta asistida a la ficha. |
| POST `/elder-pairings/device/poll` | Pública, JSON con `poll_token` | 200 con `status`. El primer sondeo autorizado tras la vinculación recibe `claimed` y los campos de sesión móvil en el mismo objeto. |

La tablet muestra `agecare://elder-join?c=<claim_code>` y los 12 dígitos
de respaldo. Conserva el `poll_token` en memoria privada. La familia
envía el valor de `c` o los dígitos como cadena, incluidos los ceros iniciales.
Las tres respuestas exitosas llevan `Cache-Control: no-store`.

Mientras espera a la familia, el sondeo devuelve `pending`. Al vencer el
plazo devuelve `expired`. Tras entregar la sesión, los sondeos posteriores
devuelven `consumed`. Si se pierde la respuesta que contenía la sesión,
la tablet debe iniciar una nueva vinculación. Una reconexión invalida las
autorizaciones anteriores que todavía esperaban entregar la sesión.

Crear y reclamar admiten diez solicitudes por minuto por IP en ventanas
independientes. El sondeo admite sesenta. Los límites son por proceso.
La familia comparte el límite de cinco operaciones por hora por dueño y
por ficha entre la generación de códigos de respaldo y las vinculaciones
autorizadas desde la tablet.
El servidor aplica el TTL configurado desde el inicio, también después
de que la familia autoriza. Guarda HMAC separados para las tres credenciales.

### La familia muestra el QR de respaldo

| Método y ruta | Entrada | Respuesta exitosa |
|---|---|---|
| POST `/patients/{patient_id}/elder-pairings` | Sin cuerpo | 201 con `pairing_id` (UUID), `link` (`agecare://pair?c=<secreto>`), `short_code` (cadena de 12 dígitos ASCII, incluidos ceros iniciales) y `expires_at`. |
| GET `/patients/{patient_id}/elder-pairings/current` | Sin cuerpo | 200 con `status` (`none`, `pending`, `expired` o `redeemed`), `expires_at` y `redeemed_at` (fechas o `null`). Si la última emisión fue cancelada, se devuelve `none`. |
| DELETE `/patients/{patient_id}/elder-pairings/current` | Sin cuerpo | 204. Cancela el código sin canjear, aunque esté vencido. Si ya estaba cancelado o no existe, el resultado también es 204. |
| POST `/elder-pairings/redeem` | JSON con `code` (secreto extraído de `c` o exactamente 12 dígitos), `device_label` opcional de hasta 40 caracteres | 200. Devuelve la forma de sesión de login móvil que se detalla abajo. La etiqueta no se almacena. |

El canje es público y las respuestas exitosas de las cuatro rutas llevan
`Cache-Control: no-store`. Los códigos solo aparecen en la respuesta de
creación. La emisión nueva cancela cualquier emisión activa anterior de
la ficha. «Activa» significa sin canjear ni cancelar a efectos del índice,
aunque la vigencia haya terminado.

Campos de la sesión devuelta por canje:

- `user_id`, `session_id` (UUID) y `email` (identificador sintético en
  `assisted.agecare.invalid`).
- `access_token` y `refresh_token`, que el cliente usa como en el login
  móvil y renueva con el cuerpo de `POST /auth/refresh`. El canje no
  establece una cookie ni cierra la sesión de otra cuenta.
- `profile_role: "elder"`, `role: null`, `email_verified: false` y
  `confirmation_status: "not_configured"`. El cliente debe usar el
  flujo asistido tras el canje, sin solicitar confirmación de correo.

Fuera del bloqueo por frecuencia, un código inexistente, mal formado,
vencido, usado, cancelado o asociado a ficha archivada devuelve 400
`INVALID_PAIRING` con mensaje «Código inválido o vencido». Si el código es
válido y ya hay un Adulto mayor con cuenta estándar, el servidor devuelve
409 `ELDER_ALREADY_LINKED`
y conserva el código pendiente. La validación del cuerpo usa el 422
habitual. Los límites de frecuencia usan 429 `RATE_LIMITED`. Con el flag
desactivado las cuatro rutas devuelven 404 `PAIRING_DISABLED`.

## Cuentas, sesiones y retiro

El canje bloquea la ficha y la fila de emparejamiento. Crear otro código,
canjearlo, archivar la ficha y aceptar por correo pasan por el mismo
bloqueo de ficha. La membresía de Adulto mayor, el uso del código y la
primera sesión se confirman en una transacción. Si ya hay una cuenta
asistida se conserva su usuario, se bloquea la fila de usuario y se
revocan sus sesiones y suscripciones push antes de emitir la nueva.

La cuenta asistida tiene un identificador no entregable y un hash Argon2
de una contraseña aleatoria de 256 bits. El login por contraseña responde
igual que para una cuenta desconocida. Las rutas de confirmación por
cuenta devuelven 403 `ASSISTED_EMAIL_UNAVAILABLE`. El correo sintético
queda fuera de la validación de invitaciones por correo. Este backend
carece de rutas de recuperación de contraseña y conserva ese alcance.

El backend tampoco tenía una ruta de retiro de miembros. Se añadió
`DELETE /patients/{patient_id}/members/elder` para el dueño familiar.
Devuelve 204 y en la misma transacción quita la membresía de Adulto
mayor, revoca sus sesiones y suscripciones push y cancela cualquier
código activo de esa ficha. Conserva la cuenta y su historial. Si no
hay Adulto mayor vinculado devuelve 404. Otras bajas quedan fuera de ese
endpoint.

## Configuración y amenazas

- `ELDER_PAIRING_ENABLED=true` y `ELDER_PAIRING_TTL_MINUTES=15` por defecto.
  Aplicar la migración antes de iniciar el código nuevo, porque el modelo
  de usuario incluye `account_kind`.
- `PAIRING_PEPPER` acepta una clave dedicada de al menos 32 caracteres.
  Si está vacía se deriva la clave con
  `HMAC-SHA256(JWT_SECRET, "agecare/elder-pairing/v1")`. Los digests
  usan dominios separados para QR y respaldo numérico y las comparaciones
  en aplicación usan `hmac.compare_digest`. Cambiar la clave efectiva
  invalida los códigos emitidos. El secreto QR tiene 256 bits. La tabla
  guarda solo HMAC y limita la misma ficha a una emisión activa.
- La creación se limita por base de datos a cinco emisiones en una hora
  por usuario y por ficha. El canje admite hasta diez solicitudes en una
  ventana móvil de un minuto por IP. Después de cinco fallos consecutivos,
  durante cinco minutos los códigos inválidos reciben 429. Se hace la
  búsqueda por HMAC para distinguir los códigos vigentes, que todavía
  pueden canjearse si queda cupo en la ventana de un minuto. Los intentos
  inválidos durante el bloqueo también consumen cupo. Este tope puede
  limitar a usuarios que compartan una IP hasta que se libere un cupo.
- El respaldo numérico tiene 10^12 combinaciones equiprobables. Con diez
  intentos por minuto y 15 minutos de vigencia, una IP puede probar hasta
  150 combinaciones por proceso durante la vigencia de un código. Si en
  ese intervalo hay como máximo 10 códigos activos a la vez, la
  probabilidad de acertar alguno al azar es como máximo
  150 × 10 / 10^12 = 1,5 × 10^-9 por IP y proceso. Solo hay un código
  activo por ficha. El limitador de canje vive en memoria y se reinicia
  con el proceso. Varias réplicas o intentos desde muchas IP necesitan
  un limitador compartido o un límite en el ingreso.
- Quien vea el QR o el código durante su vigencia puede canjearlo y
  acceder al círculo como Adulto mayor. El canje no comprueba quién
  sostiene el teléfono ni quién registró el esquema personalizado en
  el sistema operativo. Al archivar se bloquea el canje. Si se restaura
  antes del vencimiento, un código que siga vigente y sin cancelar
  vuelve a poder canjearse.
- Los eventos de auditoría omiten códigos, direcciones IP, etiquetas de
  dispositivo, tokens y datos de salud. El servidor sigue procesando
  solicitudes en HTTPS mediante el ingreso autorizado.

### IP de canje en Render

`ELDER_PAIRING_TRUST_FORWARDED_FOR=false` es el valor predeterminado.
La aplicación usa la dirección ASGI en `request.client.host`. En Render,
mantener ese valor si el ingreso agrega direcciones a una cadena que
puede contener valores del solicitante. Configurar el arranque de Uvicorn
con `--proxy-headers` y `--forwarded-allow-ips` limitado a las IP o CIDR
verificadas del ingreso. `FORWARDED_ALLOW_IPS` ofrece la misma lista
mediante variable de entorno. Confirmar la cadena real del servicio y
evitar `*` y los rangos de egreso como sustituto de los proxies de confianza.
[Render, cabeceras del proxy](https://render.com/articles/how-to-proxy-analytics-through-your-own-domain)
· [Uvicorn, configuración HTTP](https://uvicorn.dev/settings/#http)

Activar `ELDER_PAIRING_TRUST_FORWARDED_FOR=true` solo cuando el ingreso
de confianza descarte los valores del solicitante y envíe la IP real como
primer salto válido. El modo lee el primer salto que pasa `ipaddress`.
Si falta la cabecera o ningún salto es válido, usa
`request.client.host`. Resolver la IP en Uvicorn por proxies de confianza
evita depender de que el primer salto de una cadena cruda sea auténtico.
[Uvicorn, confianza en proxies](https://uvicorn.dev/deployment/#proxies-and-forwarded-headers)

### Reversión con datos

El downgrade adquiere `ACCESS EXCLUSIVE` sobre `users` y `elder_pairings`
dentro de la transacción de Alembic. Aborta antes del DDL destructivo si
existe una cuenta asistida o cualquier emparejamiento, incluidos los
vencidos, cancelados y canjeados. Así se conserva la clasificación y el
historial. Una reversión con datos requiere una decisión explícita de
migración y preservación antes de ejecutar Alembic.

## Verificación

- `pytest -q -p no:cacheprovider` con la venv local y conexiones externas
  bloqueadas. El resultado final fue 222 pruebas aprobadas, 0 fallidas y
  1 omitida, más 74 subpruebas aprobadas. La prueba omitida requiere una
  instancia desechable de PostgreSQL 16 para Spike.
- Las pruebas HTTP usaron SQLite en memoria. Verificaron autorización,
  límites, canje QR y numérico, aislamiento de errores, rollback ante fallo
  de sesión, reconexión, revocación y acceso a un endpoint real con el JWT.
  También verificaron el aislamiento de clientes detrás de un proxy,
  la cabecera desactivada o inválida y el canje vigente durante la
  penalización si queda cupo en la ventana de un minuto.
- `alembic heads` informó un único head, `elder_pairing_20261122`, con
  revisión anterior `spike_20261121`. Se generaron `elder_pairing_upgrade.sql`
  y `elder_pairing_downgrade.sql` con `--sql` en la carpeta temporal de esta
  entrega. La generación no se conectó a PostgreSQL.
- En la revisión anterior, Claude verificó la migración y cinco canjes
  simultáneos en PostgreSQL 16 desechable. Esta corrección comprueba el
  orden de la guarda en el SQL generado. Falta ejecutar la guarda con y
  sin datos en PostgreSQL 16 y validar la IP resuelta en el ingreso real.
