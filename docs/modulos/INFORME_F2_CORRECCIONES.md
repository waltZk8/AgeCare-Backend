# F2 · Informe de correcciones tras la revisión

## 1. Arquitectura, UX y valor

1. Los recordatorios y su activación se conservan ante errores transitorios. Los avisos vigentes reservan cupo dentro del máximo de 60. El servicio distingue la pérdida definitiva de acceso de una fuente sin permiso y conserva la preferencia si la programación se interrumpe.
2. La limpieza de avisos añade como máximo dos segundos de espera al cierre de sesión. La revocación remota tiene tres segundos de plazo. El borrado de token en Firebase puede continuar y se bloquea el registro de un token nuevo hasta que ese borrado termine. El servidor elimina los registros al revocar la familia de sesión.
3. Android mantiene encendida la pantalla por inactividad mientras suena la alarma y eleva el volumen de alarma al máximo cuando el sistema lo permite. Al detenerse, libera la pantalla y restaura el volumen anterior. El límite nativo sigue siendo de 60 segundos.
4. FCM usa prioridad HIGH y vigencia de 3600 segundos para ayuda, actividad realizada y novedades. El contenido sigue siendo genérico.
5. La tarjeta para activar avisos aparece en el inicio del adulto mayor, la familia y el cuidador cuando el envío está disponible y aún no se ha activado. La tarjeta de la bandeja continúa disponible.
6. A los diez segundos sin respuesta la pantalla indica que el aviso sigue sin confirmarse y muestra el 131 para urgencias. A los veinte segundos termina la espera y se habilita el reintento con el mismo identificador.
7. Un toque espera la restauración de la sesión, abre la bandeja sobre la pantalla actual y reutiliza la bandeja si ya está en la pila. Atrás recupera la pantalla de origen.

## 2. Riesgos y verificación pendiente

- Riesgo crítico de uso. AgeCare no es un servicio de emergencias. El permiso de Android, la política de audio, el apagado del teléfono, una detención forzada o la falta de conectividad pueden afectar el resultado. Una detención forzada puede impedir la restauración del volumen.
- La revisión anterior confirmó la compilación con cl.agecare.app, Firebase aplicado y el sonido incluido. La compilación del APK con estas correcciones, el volumen y su restauración en un Android físico y la entrega real de FCM quedan pendientes de verificación.
- La limpieza local se intenta con plazo. Si falla la revocación remota o el aviso ya estaba aceptado, aún puede llegar un aviso genérico durante su vigencia.

## 3. Validación

- `flutter analyze --no-pub` terminó sin incidencias (8,7 s, salida 0).
- `flutter test --no-pub` completo aprobó 373 pruebas (1 min 38 s, salida 0).
- La suite backend completa en `.venv-localqa` aprobó 317 pruebas y 110 subpruebas en 30 archivos y cuatro grupos. Una prueba de Spike quedó omitida porque requiere PostgreSQL 16 aislado. Se contabilizaron 73 advertencias entre grupos. Los cuatro grupos terminaron con salida 0.
- Las pruebas de regresión constataron el TTL anterior de 120 s, la pérdida de alarmas en arranque sin red y la pérdida de cupo al activar otro círculo tras un fallo transitorio. Los casos aprobaron con las correcciones.
- El manifiesto Android se pudo analizar y declara el permiso de modificación de audio. Los tests Dart verifican con un puerto simulado que la alarma no termina por el ciclo de vida y que se corta al minuto.
- Registros en `backend/qa-f2-correcciones-backend.log` y `frontend/build/qa-f2-correcciones-{analyze,flutter-suite}.log`.

### Archivos cambiados

- `backend/app/features/fcm.py`
- `backend/docs/modulos/avisos.md`
- `backend/tests/test_mobile_notices.py`
- `frontend/android/app/src/main/AndroidManifest.xml`
- `frontend/android/app/src/main/kotlin/cl/agecare/app/MainActivity.kt`
- `frontend/lib/core/network/api_client.dart`
- `frontend/lib/core/reminders/mobile_push.dart`
- `frontend/lib/core/reminders/reminder_service.dart`
- `frontend/lib/features/auth/presentation/providers/session_provider.dart`
- `frontend/lib/features/notifications/help_alarm_screen.dart`
- `frontend/lib/features/notifications/phone_push_settings.dart`
- `frontend/lib/features/notifications/reminder_settings.dart`
- `frontend/lib/features/patients/presentation/screens/elder_home.dart`
- `frontend/lib/features/patients/presentation/screens/patient_workspace_screen.dart`
- `frontend/lib/main.dart`
- `frontend/test/mobile_api_test.dart`
- `frontend/test/mobile_notices_test.dart`
- `frontend/test/reminder_service_test.dart`

La guía operativa de Avisos se actualizó con el comportamiento sin conexión y con los límites de cierre, audio y entrega.

**Autoevaluación de responsabilidad y calidad.** Se mantuvieron las dependencias existentes. Las pruebas locales cubren las regresiones descritas. La validación en un Android físico y la entrega real siguen pendientes para el cierre de QA.

