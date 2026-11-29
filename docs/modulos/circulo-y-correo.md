# Cuenta, invitaciones y correo

La app usa códigos pegados en las pantallas de confirmación, invitación y recuperación. En confirmación e invitación acepta 12 dígitos con espacios o guiones y códigos largos pegados completos. El correo agrupa los códigos de 12 dígitos para facilitar su lectura.

| Flujo | Validación y plazos |
| --- | --- |
| Confirmar correo | Con `X-AgeCare-Client: mobile`, el código tiene 12 dígitos, vence en 15 minutos y se verifica en la cuenta iniciada. La ruta compatible acepta un token de 32 bytes aleatorios codificado en formato apto para URL y con vigencia de 24 horas. El servidor guarda el hash SHA-256. Repetir una confirmación ya aplicada puede devolver `already_verified` sin abrir ni renovar una sesión. [Código](../../app/features/email_confirmation.py) |
| Invitación | Se vincula al correo y al perfil invitado. Dura siete días y se usa una vez. Se guarda el hash del código, y generar otra invitación para el mismo correo y círculo vence la pendiente anterior. La creación devuelve el código en `token`. [Código](../../app/features/circle_router.py) |
| Recuperación | Se solicita con el correo y el código completo se pega en la app. Caduca en 15 minutos, se guarda mediante hashes HMAC y se puede consumir una sola vez. [Código](../../app/features/auth/password_recovery.py) |

Desde Mi cuenta, una persona autenticada puede solicitar el reenvío. La emisión se serializa por cuenta y deja al menos un minuto entre solicitudes que emiten código. Un reenvío válido reemplaza el código previo. `POST /api/v1/auth/confirmation-email` también limita a tres solicitudes por IP por minuto. Si hay un código reciente, devuelve `cooldown`. Si la cuenta ya está confirmada, devuelve `verified`.

## Configuración y diagnóstico

El correo transaccional usa la API HTTPS de Brevo. En el servidor configura `EMAIL_ENABLED`, `BREVO_API_KEY` y `EMAIL_FROM`. El remitente debe estar habilitado en Brevo.

1. Busca `confirmation_email_configuration_ready` o `confirmation_email_not_configured` en los logs. El arranque usa `source=startup`. La emisión de una confirmación pendiente vuelve a comprobarlo con `source=request`. `missing` enumera solo los nombres de las variables que faltan o no están habilitadas. Una clave formada solo por espacios se considera ausente.
2. Si falta configuración, `confirmation_status` devuelve `not_configured` sin revelar detalles. Si está lista, un rechazo del proveedor aparece como `confirmation_delivery_rejected` con el estado HTTP, y un fallo de conexión como `confirmation_delivery_transport_error`. El cliente recibe `failed` y la cuenta sigue creada.
3. `sent` confirma que Brevo aceptó la solicitud. Comprueba la recepción del código y su aceptación en la app con una cuenta de prueba. Para invitación se registran `invitation_delivery_rejected` o `invitation_delivery_transport_error`. Para recuperación, el fallo de entrega se registra como `password_recovery_delivery_unavailable`.

El diagnóstico de confirmación registra nombres o estados, sin valores de configuración, códigos ni direcciones. Las [pruebas de configuración](../../tests/test_email_configuration.py) y las [pruebas del proveedor](../../tests/test_email_provider_http.py) sustituyen el correo.
