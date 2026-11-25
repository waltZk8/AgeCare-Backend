# Avisos, recordatorios y «Necesito ayuda»

## Avisos en Android

En la bandeja y en el inicio de los círculos de adulto mayor, familia y cuidador, «Activar avisos» explica el permiso antes de solicitarlo. En el inicio se muestra cuando el envío está disponible y los avisos aún están desactivados. La sesión registra el teléfono y vuelve a registrar el token al renovarse. Al salir, la revocación de la sesión elimina su registro en el servidor y la app intenta limpiar los avisos y borrar el token local. La app limita la espera de limpieza de avisos a dos segundos y la del cierre remoto a tres segundos. El servidor conserva hasta cinco registros por usuario y dirige el envío a sesiones vigentes. La bandeja sigue disponible cuando el envío móvil está desactivado.

La pantalla bloqueada muestra avisos genéricos de ayuda, actividad realizada o novedades. FCM envía las tres categorías con prioridad alta y una vigencia de una hora. Los canales Android con versión son `agecare_help_v1` y `agecare_updates_v1`. Al tocar un aviso se abre la bandeja después de restaurar la sesión. Atrás vuelve a la pantalla que quedó debajo y los toques repetidos reutilizan la bandeja abierta. Los recordatorios locales usan un canal separado.

## Configurar el proyecto Firebase de la empresa

1. Registra en el proyecto Firebase una aplicación Android cuyo identificador coincida con el APK de distribución. El valor por defecto es `cl.agecare.app`. La variante QA usa `cl.agecare.app.qa`.
2. Descarga **google-services.json** a `frontend/android/app/google-services.json`. Consérvalo fuera del historial. Gradle aplica Google Services cuando el archivo incluye un cliente para el identificador efectivo. La distribución sigue requiriendo firma propia y el identificador aprobado en `AGECARE_ANDROID_APPLICATION_ID`.
3. Genera el **JSON privado de la cuenta de servicio** autorizada para Firebase Cloud Messaging HTTP v1 en el mismo proyecto. Gestiona ese archivo en un gestor de secretos. En Render, guarda su contenido completo en la variable secreta `FCM_SERVICE_ACCOUNT_JSON`. El servidor valida el ID del proyecto, el correo y la clave RSA. Una variable ausente o inválida deja el envío móvil desactivado.
4. Aplica la migración `mobile_notices_20261201` antes de desplegar el backend. Recompila y firma el APK con el archivo Android nuevo. Confirma que el APK y el servidor corresponden al mismo proyecto antes de habilitar cuentas reales.

El cambio desde un APK con otro identificador instala una aplicación separada, con su propia sesión, permisos y almacenamiento. Para Spike, confirma con el proveedor que su configuración permite el identificador y la firma de distribución aprobados.

El servidor utiliza OAuth y FCM por HTTPS con destinos fijos. El envío móvil funciona de forma independiente del web push. Firebase Messaging 17.1.0 de Flutter marca las APIs del token como obsoletas y recomienda un registro que devuelve un ID de instalación. Por ahora, el contrato de AgeCare usa el token de registro de HTTP v1. La transición a IDs de instalación requiere verificación integral de cliente y servidor.

## Pedido de ayuda

Tras confirmar, Android reproduce una alarma local en bucle durante un máximo de 60 segundos. Mientras suena, impide que la pantalla se apague por inactividad en primer plano y eleva al máximo el volumen de alarma si la política del teléfono lo permite. Al terminar, libera la pantalla y restaura el volumen anterior. Se detiene con «Detener alarma», al salir de la pantalla de ayuda dentro de la app o al abrir el marcador con «Llamar al 131». El usuario también puede preparar un mensaje en Familia.

El servidor guarda el pedido antes del envío, limita los pedidos nuevos a tres por minuto por usuario y avisa a familiares y cuidadores del círculo. Cada proceso del servidor también limita los intentos, incluidos los reintentos, a doce por minuto por usuario. El mismo identificador reintenta el envío si no consta que FCM haya aceptado un equipo. Una respuesta perdida puede dejar un envío en estado incierto. La aceptación de FCM confirma su recepción técnica. La entrega y lectura requieren comprobaciones separadas.

Si a los diez segundos sigue sin respuesta, la app indica que el aviso aún no se confirma y muestra el 131 para urgencias. A los veinte segundos termina la espera y permite volver a intentar con el mismo identificador.

## Recordatorios locales

Se programan hasta 60 próximos recordatorios por instalación, ordenados por hora. Se incluyen tomas pendientes dentro de las próximas 24 horas, actividades pendientes hasta siete días y controles a las 09:00 de Santiago el día registrado. El permiso de cada fuente se verifica de forma independiente. La app actualiza la programación al entrar, volver del segundo plano y tras modificar registros desde el dispositivo.

Android puede ejecutar recordatorios programados con la app cerrada. La programación se puede restaurar al reiniciar cuando el sistema entrega el evento correspondiente. Se usa la hora exacta cuando la persona concede el permiso especial. En otro caso, Android puede retrasar el aviso. El horizonte solo se renueva al abrir o volver a la app. Sin conexión, los cambios de otros integrantes no se reflejan de inmediato.

Ante falta de red, demora, error de servidor o respuesta inválida, se conservan los avisos programados y la preferencia del círculo. Sus cupos se reservan dentro del máximo de 60 hasta poder revalidar. Una programación interrumpida mantiene la preferencia para volver a intentar. La pérdida confirmada de acceso al círculo, el permiso de notificaciones revocado, la desactivación explícita y el cierre o cambio de sesión retiran los avisos correspondientes. Si una fuente pierde acceso y otra sigue disponible, los avisos de la fuente autorizada siguen programándose.

## Límites de entrega

El teléfono debe estar encendido y con los permisos adecuados. La conectividad, el volumen de alarma, No molestar, el ahorro de batería y la detención forzada pueden afectar el resultado. AgeCare no es un servicio de emergencias.

Al cambiar de cuenta, la app retira los avisos visibles de estos canales e intenta invalidar el registro anterior. Si un borrado de token sigue en curso en Firebase, la app aplaza el registro de la cuenta siguiente hasta que termine. Un cierre sin conexión puede impedir la revocación en el servidor y en FCM. Mientras el token y la sesión anterior sigan vigentes (hasta 30 días con la configuración predeterminada), el teléfono puede recibir avisos genéricos nuevos de la cuenta anterior. La app reintenta borrar el registro al abrirse o volver al primer plano. El acceso a la bandeja exige una sesión vigente.

El envío móvil de esta fase corresponde a Android. iOS conserva los recordatorios existentes. Para avisos remotos en iOS faltan la app de Firebase y su `GoogleService-Info.plist`, las capacidades y credenciales APNs, el registro de dispositivos iOS en el servidor y las pruebas firmadas en un teléfono. También requiere una implementación nativa para la alarma local y el marcador.
