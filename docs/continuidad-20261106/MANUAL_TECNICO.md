# AgeCare — manual de continuidad del prototipo móvil

Versión de trabajo: 06/11/2026 (Santiago). Acompañar con `ESTADO_Y_ENTREGA.md`, `FUENTES_Y_DECISIONES.md` y la evidencia de QA. No constituye una política legal ni una aprobación para tratar datos clínicos reales.

## 1. Arquitectura y entornos

```mermaid
flowchart LR
  A[Flutter Android e iOS] --> B[FastAPI Python]
  W[Web previa] --> B
  B --> P[PostgreSQL mediante SQLAlchemy]
  B --> E[Brevo: correo si está configurado]
  B --> N[NVIDIA: asistente si está configurado]
  Q[APK QA en emulador] --> L[API QA en localhost]
  L --> S[SQLite con datos ficticios]
  T[Pruebas de concurrencia] --> D[PostgreSQL 16 en Docker local]
```

Las pantallas móviles están escritas en Dart/Flutter. Android Studio aporta SDK/emulador y herramientas de compilación; no convierte el HTML de la web en aplicación móvil. Android e iOS comparten el código Flutter, pero cada plataforma necesita compilación, firma y pruebas propias.

Los dos repositorios separan cliente y API: `AgeCare-Frontend` contiene Flutter y `demo-web`; `AgeCare-Backend` contiene API, modelos y migraciones. Permite mantener clientes distintos sobre el mismo contrato y desplegar la API independientemente. No son dos bases de datos por el hecho de existir dos repositorios.

Render y Vercel pertenecen a la infraestructura previa. El código móvil incluye una URL predeterminada de Render; esa URL configurada no prueba que un despliegue esté actualizado. La conexión de PostgreSQL se inyecta mediante `DATABASE_URL`; no se copiaron credenciales de Neon a la app. Este avance no migró ni reinició producción.

Docker se utilizó aquí para ejecutar PostgreSQL 16 local y comprobar migraciones, bloqueos y concurrencia. El contenedor dispone de un volumen nuevo y puerto enlazado solo a `127.0.0.1`. El SonarQube utilizado históricamente es otra herramienta/contenedor; no se recalcularon sus métricas para esta entrega. Los usuarios reales no se almacenan dentro de la APK ni en el contenedor QA.

## 2. Estructura útil para continuar

| Ubicación | Responsabilidad |
|---|---|
| Frontend `lib/main.dart` | Inicialización, tema, idioma, tamaño de texto y diagnóstico operativo |
| `lib/core/network` | Cliente Dio, renovación de sesión, errores y traducción del contrato API |
| `lib/core/storage` | Tokens en almacenamiento seguro; escritura serial de la pareja de sesión |
| `lib/core/router` | Navegación, sesión, confirmación y guard de marketplace |
| `lib/core/theme` | Paleta del logo, tipografía local y contraste |
| `lib/core/reminders` | Recordatorios locales de revisión, con límites y limpieza al salir |
| `lib/core/diagnostics` | Metadatos acotados sin cuerpos, tokens ni datos clínicos |
| `lib/features/auth` | Registro, acceso, cuenta, confirmación y recuperación |
| `lib/features/patients` | Círculos, fichas, invitaciones, resumen y contenedor de módulos |
| `lib/features/chat`, `routine`, `controls` | Mensajes, agenda diaria/mensual y controles compartidos |
| `lib/features/photos`, `medications`, `vitals` | Fotos privadas, planes/tomas y lecturas simuladas |
| `lib/features/settings`, `notifications` | Más, accesibilidad local y bandeja de avisos |
| `lib/features/assistant`, `marketplace` | Consulta del asistente y contacto entre familias/cuidadores |
| `test` | Pruebas unitarias y de widgets |
| `integration_test/mobile_master_plan_test.dart` | Suite nativa con regresión de cuatro roles y funciones nuevas |
| Backend `app/api` | Router y autenticación de dependencias |
| `app/features` | Endpoints y reglas de negocio |
| `app/models`, `alembic/versions` | Modelo SQLAlchemy y evolución de esquema |
| `app/core` | Configuración, seguridad, capacidades, errores y trazabilidad |
| `app/jobs/medication_schedule.py` | Extensión de programación de dosis, sin calcular tratamientos |
| `tools/mobile_qa_server.py` | Servidor localhost explícitamente habilitado, con datos ficticios |
| Backend `tests` | Regresión HTTP/servicios; bases efímeras y proveedores sustituidos |

## 3. Autorización y datos

La identidad de la cuenta y la membresía en cada paciente son conceptos distintos. Elegir “Médico” en el registro no concede acceso a todos los pacientes. El servidor comprueba la membresía y la capacidad de la operación; ocultar un botón no sustituye ese control.

- Familiar y Médico pueden registrar/editar los planes de medicamentos según la decisión posterior del propietario.
- Cuidador puede consultar el plan y registrar administración u omisión; una omisión requiere motivo.
- Cuidador puede compartir fotografías en sus círculos, conforme a la autorización posterior que sustituye la restricción Premium de la maqueta antigua.
- Adulto mayor mantiene su navegación simplificada. El dispositivo tablet es una preferencia de UX; no una elevación de permisos.
- Marketplace solo corresponde al perfil Familiar/Cuidador. Aceptar una consulta no añade una membresía ni concede acceso a información clínica.
- El backend sigue siendo la autoridad ante cambios de rol, retiro del círculo y archivo de fichas.

No duplicar reglas clínicas ni permisos solo en Flutter. Añadir pruebas negativas contra la API cuando una operación afecte datos de otra persona.

## 4. Acceso y recuperación

Las contraseñas se guardan mediante Argon2; la app conserva tokens con `flutter_secure_storage`, no la contraseña. Los secretos de servicios permanecen en el servidor. `--dart-define` es configuración compilada, no un almacén seguro para claves privadas.

Flujo nuevo de recuperación:

1. `POST /api/v1/auth/password/recovery` con `email`; responde 202 sin cuerpo, exista o no una cuenta. La pantalla describe una aceptación condicional, no afirma entrega garantizada.
2. Si el servicio está habilitado, se genera un código aleatorio de 32 bytes, se guarda solo SHA-256 y se envía mediante el proveedor existente. Vigencia: 15 minutos; límite por cuenta e IP.
3. La persona copia el código completo en “Recuperar contraseña”. Este avance usa código, no un deep link móvil registrado.
4. `POST /api/v1/auth/password/reset` con `reset_token` y `new_password`; valida formato, contraseña y uso/vigencia del código.
5. Dentro de la transacción se bloquea la cuenta, se vuelve a comprobar el código, se actualiza el hash y se revocan todas sus familias de sesión y suscripciones push. El código no puede reutilizarse.
6. Se exige un nuevo login. Los accesos antiguos sin identificador de sesión también se rechazan después del restablecimiento.

Los límites por IP existentes son por proceso y no bastan para varias réplicas. Antes de escalar hay que escoger un control compartido dentro de la infraestructura aprobada. No se añadió un proveedor ni un gasto para resolverlo de forma implícita.

## 5. Backend local y pruebas reproducibles

En una terminal situada en el repositorio backend, con un entorno virtual propio:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install pip==26.2
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:DATABASE_URL='postgresql+asyncpg://qa:fictional@127.0.0.1:65432/qa'
$env:JWT_SECRET='local-fictional-testing-secret-minimum-32'
$env:EMAIL_ENABLED='false'
$env:AI_ENABLED='false'
$env:PUSH_ENABLED='false'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Las pruebas sustituyen la base por bases efímeras donde corresponde. La URL ficticia anterior no debe reemplazarse por la de producción para ejecutar la suite.

Para el servidor de demostración, en otra terminal del backend:

```powershell
$env:AGECARE_QA_MODE='local-synthetic'
.\.venv\Scripts\python.exe tools/mobile_qa_server.py
```

El script fuerza servicios externos deshabilitados, enlaza solo localhost y crea `.qa-local/mobile-fixtures.sqlite`. Conserva los registros entre arranques; no incluye endpoint de reinicio o borrado. `AGECARE_QA_DATA_DIR` permite elegir otra carpeta local explícitamente. Debe permanecer fuera de Git. Sin el indicador `AGECARE_QA_MODE`, el script se niega a arrancar.

Credenciales exclusivamente ficticias de este servidor: `family.qa@example.com`, `caregiver.qa@example.com`, `doctor.qa@example.com`, `elder.qa@example.com`; contraseña de demostración `AgeCareTest123!`. Están verificadas mediante fixture para las pruebas, no por un envío real. No usar estas credenciales en ningún servicio real ni en producción. El perfil publicado “Cuidador QA de demostración” no representa a una persona disponible.

El entorno usado para verificar esta entrega es `.venv-secure-20261106` junto a los repos originales. Se preservó el entorno anterior; no debe confundirse su análisis de dependencias con el del entorno actualizado.

## 6. Flutter, emulador y APK QA

Desde el frontend, con Flutter instalado y el emulador oficial Android activo:

```powershell
flutter pub get
flutter analyze
flutter test --timeout=60s
flutter run -d emulator-5554 --dart-define=MOBILE_QA=true --dart-define=API_BASE_URL=http://10.0.2.2:8741
```

`10.0.2.2` es la dirección del PC anfitrión desde el emulador oficial. No significa la misma dirección en un teléfono físico, iPhone o BlueStacks. Para esos dispositivos se debe definir un backend QA accesible y seguro; no exponer improvisadamente el servidor de fixtures a Internet.

Compilación de demostración, sin ejecutar la suite nativa al abrir:

```powershell
flutter build apk --debug --target=lib/main.dart --dart-define=MOBILE_QA=true --dart-define=API_BASE_URL=http://10.0.2.2:8741 --no-android-gradle-daemon
```

Resultado estándar: `build/app/outputs/flutter-apk/app-debug.apk`. Es una APK debug, con tamaño y rendimiento distintos de una distribución optimizada. El paquete QA está separado de `com.example.agecare_frontend`; no reemplaza sus datos ni habilita cuentas reales.

Prueba nativa:

```powershell
flutter test integration_test/mobile_master_plan_test.dart -d emulator-5554 --dart-define=MOBILE_QA=true --dart-define=API_BASE_URL=http://10.0.2.2:8741
```

En este PC también se compiló e instaló el target de integración directamente y se leyó su veredicto en `code_cache/agecare-medications-result.json` dentro del paquete QA. El veredicto se acepta solo si `started_at` es posterior a la instalación registrada y el hash corresponde a la APK de prueba; no reutilizar un JSON antiguo como evidencia nueva.

Las pruebas de fotografías sustituyen el selector por una imagen ficticia. No confundirlas con una comprobación del selector del sistema. Las capturas opcionales de widgets se habilitan mediante `CAPTURE_QA=true` y se guardan en `build/qa`, sin depender de carpetas hermanas de un PC particular.

## 7. Migraciones y PostgreSQL

Última revisión de esta entrega: `password_reset_20261106`, después de `vitals_20261104` y `medications_20261104`. SQLite no prueba las particularidades de PostgreSQL; por eso se ejecutó la cadena completa en PostgreSQL 16 aislado.

Procedimiento previo a una entrega oficial:

1. Confirmar entorno, rama y URL objetivo sin imprimir la conexión ni sus credenciales.
2. Disponer de respaldo o punto de restauración, comprobar que se puede restaurar y acordar la ventana si corresponde.
3. Ensayar `alembic upgrade head` en una base aislada equivalente; comprobar revisión y tablas.
4. Probar concurrencia de creación/edición, acceso por rol y restablecimiento de contraseña.
5. Aplicar la migración antes de habilitar el código que consulta las tablas nuevas; verificar health/readiness y flujos existentes.
6. Si falla la aplicación, revertir a un artefacto compatible. No ejecutar `downgrade` destructivo ni borrar tablas con usuarios reales por rutina.

El script de evidencia `check_postgresql.py` valida que el destino sea el contenedor QA local creado para este trabajo. Sus registros ficticios se conservan. El archivo `postgres-instance.json` contiene nombres y puerto, no la contraseña.

## 8. Avisos, asistente y fotos

La bandeja `/notifications` deriva avisos de registros y vuelve a comprobar visibilidad al marcarlos leídos. El cliente solo acepta destinos internos conocidos; las pantallas de destino revalidan su acceso. Los recordatorios locales previos invitan a revisar la app: no garantizan una toma ni una atención clínica.

El backend posee mecanismos de web push, que no equivalen a FCM/APNs nativos implementados y probados. No se habilitaron notificaciones remotas nuevas en esta entrega.

El asistente utiliza el endpoint del backend por paciente. No se incorpora ninguna clave NVIDIA al APK. La UI cancela o descarta respuestas antiguas al salir/volver y muestra un error cuando el proveedor no está configurado. Hace falta evaluar la minimización de texto libre, la configuración real y sus respuestas antes de usar datos reales; no se afirma anonimización total ni validación clínica.

Las fotos se validan, limitan y normalizan antes de almacenarse; no se publican URLs abiertas por este avance. La implementación actual usa almacenamiento del backend/modelos existentes, no una nueva integración Supabase ni un servicio de archivos añadido por iniciativa propia. La arquitectura de documentos y la retención aprobada siguen requiriendo revisión antes de un piloto.

## 9. Registros, diagnóstico y secretos

Backend: método, plantilla de ruta, estado, duración e ID de solicitud UUID; los errores inesperados guardan tipo y ubicación de código, sin texto de excepción ni parámetros SQL. Se evita un segundo traceback no filtrado del servidor ASGI y se sustituyen sus access logs con URLs concretas. No activar `DB_ECHO` con datos reales.

Móvil: máximo de 60 eventos en memoria, con categoría, fecha, estado HTTP e ID UUID válido. No admite cuerpos, URLs, contraseñas, preguntas ni respuestas clínicas. El búfer se limpia al cerrar la sesión; eso no borra registros ya emitidos por el sistema operativo. No hay un SDK de telemetría de terceros ni un envío remoto añadido.

Las políticas de retención, acceso operativo, alertas y auditoría de quién consultó cada expediente aún deben acordarse. Los metadatos operativos no sustituyen una bitácora clínica completa.

Variables principales por nombre, sin sus valores reales: `DATABASE_URL`, `DATABASE_SSL`, `JWT_SECRET`, `ENVIRONMENT`, `CORS_ORIGINS`, `EMAIL_ENABLED`, `BREVO_API_KEY`, `EMAIL_FROM`, `APP_PUBLIC_URL`, `AI_ENABLED`, `AI_MODEL`, `NVIDIA_API_KEY`, `PUSH_ENABLED`, claves web push y el indicador del simulador. En Flutter: `API_BASE_URL`, `MOBILE_QA`, `USE_MOCKS` y los indicadores de funciones existentes. Revisar el contrato/código antes de añadir variables que no existan.

## 10. Firma, iOS y publicación

Android release ya no usa la clave debug silenciosamente. El bloqueo de distribución exige `AGECARE_KEYSTORE_PATH`, `AGECARE_KEYSTORE_PASSWORD`, `AGECARE_KEY_ALIAS` y `AGECARE_KEY_PASSWORD`, además de un identificador oficial distinto de `com.example`. No se generó una identidad de firma oficial ni se pidieron secretos por chat.

iOS/iPadOS requiere macOS/Xcode, configuración de firma, identificador y un canal de instalación válido. El código común no demuestra funcionamiento en iPhone/iPad. Se corrigió el nombre visible a AgeCare, pero no se ejecutó una compilación Apple. Antes de usar Codemagic hay que comprobar cuenta y cuotas gratuitas; no se activó un flujo de pago ni se inscribió una cuenta Apple.

La rama de revisión móvil desactiva el despliegue automático de esa rama en Vercel. Eso no fusiona ni publica una nueva versión oficial. Los cambios de producción requieren comprobar el entorno objetivo y sus condiciones de reversión, aunque exista autorización general del propietario.

## 11. Próxima continuación

Leer primero el estado y las fuentes compactas. No releer todo Drive ante una decisión rutinaria. Priorizar: comprobar la APK final y sus hashes, revisar en Android físico, completar QA iOS, validar correo real con destinatario autorizado, configurar push nativo si procede y resolver consentimiento/retención. Completar interfaz de archivos profesionales si está en alcance. No declarar terminadas tareas sin evidencia de su entorno.

El contrato completo generado desde el backend de entrega queda en `backend/docs/continuidad-20261106/openapi-verificado.json`. Al cambiar rutas, regenerarlo y repetir las pruebas correspondientes.
