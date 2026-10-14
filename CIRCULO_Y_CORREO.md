# Perfiles, círculo, chat y confirmación de correo

## Alcance

Registro con perfil declarado Familia, Cuidador, Médico o Adulto mayor. Elegir un perfil no concede acceso a una persona: cada recurso valida su membresía. Familia inicia un círculo al crear la ficha; el responsable invita a los demás por correo y rol. Aceptar la invitación exige correo confirmado, destinatario coincidente, token vigente y no utilizado. Un perfil Médico declarado no acredita una habilitación profesional.

Chat textual compartido por círculo, guardado en PostgreSQL. Autor y rol se obtienen de la sesión/membresía, nunca del cliente. Lectura paginada de 30 mensajes (máximo configurable 100); el frontend consulta novedades cada cinco segundos mientras la sección está abierta. No se han implementado audio, adjuntos, marketplace, moderación, revocación de integrantes ni notificaciones push.

## Correo

Se integra Brevo por su API HTTPS, porque Render Free bloquea SMTP en los puertos 25, 465 y 587. El proveedor/remitente debe ser habilitado por el usuario. No se creó una cuenta de Brevo ni se envió correo real en estas pruebas.

Plantilla: saludo personalizado, logo AgeCare servido desde el origen público, colores azul/lavanda/amarillo, enlace Confirmar mi correo y versión de texto. El cliente de correo puede bloquear imágenes externas; el nombre AgeCare también está escrito en texto.

Los tokens son aleatorios de 256 bits, guardados solo como SHA-256 y válidos 24 horas. El enlace usa un fragmento: `/conectado#confirmar=...`. No se registra el token ni se devuelve el enlace desde el endpoint público. El frontend retira el fragmento y confirma mediante POST al pulsar el botón. Se controla un único uso y reenvío con un minuto de espera. Bloqueos en orden usuario → token evitan la inversión entre confirmar y reenviar.

La respuesta `confirmation_status=sent` significa aceptación por el proveedor, no prueba de entrega en bandeja. Si el proveedor falla, la cuenta permanece creada y el cliente muestra el fallo. Sin servicio configurado se devuelve `not_configured`; no se afirma que se envió correo. El correo confirmado habilita aceptar/crear invitaciones, pero no acredita identidad profesional. El piloto mantiene login y fichas propias disponibles aunque el correo esté pendiente.

## Variables en Render, exclusivamente privadas

| Variable | Valor |
|---|---|
| EMAIL_ENABLED | `true` después de habilitar remitente/API |
| BREVO_API_KEY | Clave API de Brevo; nunca clave SMTP ni valor en frontend/GitHub |
| EMAIL_FROM | Dirección de remitente verificada y habilitada en Brevo |
| APP_PUBLIC_URL | Origen HTTPS de la interfaz, sin `/conectado` ni otra ruta |

Mantener las variables de Neon, JWT y NVIDIA existentes. No poner claves en código ni compartirlas en el chat.

## Orden de despliegue y revisión

1. Revisar/fusionar el PR del backend. El comando existente `python -m alembic upgrade head && ...` aplica la migración antes de arrancar. Añade columnas/tablas; las cuentas y fichas existentes se conservan. Las cuentas anteriores quedan con perfil Familia y correo pendiente.
2. Esperar Render Live. Revisar el Preview del PR #2 actualizado del frontend. Requiere esta API; las pantallas de perfil/chat nuevas no están completas con el backend anterior.
3. Crear cuenta gratuita de Brevo y completar su habilitación transaccional y verificación de remitente. Si usa un dominio propio, requiere su autenticación; un dominio institucional no debe considerarse controlado por el alumno.
4. Configurar las variables privadas. Para revisar el correo antes de fusionar el frontend, APP_PUBLIC_URL puede ser el origen del Preview; ese Preview exige acceso de Vercel. Después cambiarlo al dominio de producción.
5. Solicitar confirmación desde Más → Mi cuenta. Verificar recepción real, enlace, mensaje de confirmación y reenvío. Registrar cuatro cuentas ficticias, confirmar cada correo, invitar e intercambiar mensajes. Comprobar que otra cuenta no ve el círculo.
6. Solo después fusionar el frontend y comprobar otra vez el recorrido en producción. Todavía no se genera una APK ni se completan los módulos clínicos/calendario.

## Pruebas locales

Instalar `requirements-test.txt`; ejecutar `python -m unittest discover -s tests` con DATABASE_URL y JWT_SECRET ficticios, no con secretos de producción. La base de pruebas es SQLite efímera con claves foráneas; tipos ARRAY/JSONB se sustituyen únicamente en el proceso de tests. No valida por sí sola la concurrencia ni la migración ejecutada en PostgreSQL; se generó además el SQL PostgreSQL de Alembic sin conectar a Neon.

La prueba de navegador local utiliza esta API y una base efímera reales, con envío de correo sustituido por un sumidero local. No demuestra entrega real por Brevo.

## Límites relevantes

Los límites por IP siguen en memoria por proceso. No hay cola durable de correo ni monitor de rebotes; ante fallo se usa reenvío explícito. Tokens de sesión sin revocación/rotación persistente, recuperación de contraseña, textos legales y validación profesional siguen pendientes. Las invitaciones requieren compartir el código con el destinatario; este incremento envía solo la confirmación de registro/reenvío. Usar información ficticia durante la revisión.

Fuentes: https://render.com/docs/free ; https://developers.brevo.com/reference/send-transac-email ; https://help.brevo.com/hc/en-us/articles/208589409-About-Brevo-s-pricing-plans

## Diagnóstico de configuración en Render

El servidor registra al arrancar `confirmation_email_configuration_ready source=startup` si tiene la configuración mínima, o `confirmation_email_not_configured source=startup missing=...` con los nombres ausentes. El mismo diagnóstico se repite al solicitar un correo pendiente (`source=request`). No registra claves, direcciones, enlaces ni valores de las variables. Una clave formada solo por espacios se considera ausente.

Después de desplegar, buscar `confirmation_email_` en los logs de Render. Si aparece `missing=EMAIL_ENABLED`, comprobar el valor `true` en el servicio desplegado; `missing=BREVO_API_KEY` o `missing=EMAIL_FROM` identifica el campo vacío en ese proceso. Si aparece `configuration_ready`, la siguiente etapa es revisar si el proveedor acepta el envío (`confirmation_delivery_rejected status=...` o `confirmation_delivery_transport_error`). El estado `ready` de esta configuración no demuestra entrega en la bandeja del destinatario. La respuesta pública de la API sigue siendo `not_configured` sin detalles internos.

Pruebas de este ajuste: 42/42 Python aprobadas, incluyendo lectura de los nombres de variables usados en Render, diagnóstico individual sin exposición de valores y ausencia de escritura/envío cuando falta configuración. No se consultaron variables privadas de Render ni se envió correo real desde las pruebas.
