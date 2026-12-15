# AgeCare Backend

API para la app móvil AgeCare. Organiza fichas y círculos de apoyo para personas mayores, familiares, cuidadores y médicos. El servidor aplica permisos por cuenta y membresía del círculo.

## Disponible en la API

- Registro, inicio y cierre de sesión, confirmación y recuperación por código, invitaciones y vinculación asistida por QR. Cada cuenta tiene una sola sesión activa: al iniciar en otro equipo, la anterior queda reemplazada.
- Fichas y círculos: miembros (incluye sacar integrantes), resumen, chat y adjuntos, fotos, actividades, bitácora clínica con controles, exámenes, indicaciones y notas, medicación y registro de tomas según el rol. Una cuenta Familia tiene una sola ficha activa.
- Perfil médico: sin chat, con signos vitales y documentos clínicos (PDF y Word). Los términos y la privacidad se aceptan de forma obligatoria.
- Planes Gratis y Pro, Marketplace de cuidadoras y artículos, y reseñas de cuidadoras. La aprobación de cuidadoras pasa por la consola de administración.
- Bandeja de avisos, noticias (incluye ciencia), consultas entre familias y cuidadoras, y asistente con contexto autorizado, aislado por círculo y perfil, cuando se configura su proveedor.
- Reloj inteligente con Spike: vinculación con consentimiento, lectura por consulta de pulso y pasos y, con una autorización aparte, sueño y oxígeno. Resumen de signos vitales por ficha (`GET /patients/{id}/vitals/summary`) y resúmenes diario y semanal calculados en el servidor, sin IA, que el asistente puede citar. [Spike](docs/spike.md)
- Alertas de tomas, de signos vitales y de caídas simuladas, y relevo de cuidadoras. Los pedidos de ayuda no son un servicio de emergencias.
- Avisos y recordatorios: registro de dispositivos Android, envío FCM HTTP v1, pedido de ayuda, aviso de actividad realizada y consulta de próximas fechas. [Guía de avisos](docs/modulos/avisos.md)
- Integración con la consola de administración, según el contrato de [docs/integracion-consola.md](docs/integracion-consola.md).
- Cifrado opcional de archivos y textos sensibles: se activa al definir `FILE_ENCRYPTION_KEY`, y `scripts/cifrar_archivos.py` cifra lo guardado antes. Si se pierde la clave, los datos cifrados no se recuperan.

## Tecnología y estructura

Python, FastAPI y Uvicorn para la API, SQLAlchemy con asyncpg para PostgreSQL y Alembic para migraciones. El correo transaccional usa la API HTTPS de Brevo.

| Ruta | Contenido |
| --- | --- |
| [app/](app/) | Arranque, API v1, configuración, modelos y módulos |
| [alembic/](alembic/) | Migraciones de PostgreSQL |
| [tests/](tests/) | Pruebas de API y servicios con datos ficticios |
| [scripts/](scripts/) | Herramientas de desarrollo y QA local |
| [docs/](docs/README.md) | Guías y alcance |
| [Dockerfile](Dockerfile) y [render.yaml](render.yaml) | Imagen del servidor y Blueprint de Render |
| [.github/workflows/ci.yml](.github/workflows/ci.yml) | Integración continua: migraciones con una sola cabeza, pruebas y cobertura |

## Integraciones externas

La API puede arrancar sin habilitar estos proveedores. Cada función depende de la configuración que le corresponde.

| Integración | Estado y uso |
| --- | --- |
| Brevo | Envío opcional de confirmaciones, invitaciones y recuperación. El envío de códigos para altas nuevas requiere un remitente y credenciales válidos. [Correo](docs/modulos/circulo-y-correo.md) |
| NVIDIA | El asistente se habilita con su configuración de servidor y usa el modelo para las consultas que lo requieren. [Asistente](docs/modulos/asistente.md) |
| Gemini | La ingesta opcional de noticias usa Gemini a partir de fuentes RSS. Su activación es independiente de la consulta de las noticias ya publicadas. [Noticias](docs/news_gemini.md) |
| FCM | Envío Android opcional, condicionado a `FCM_SERVICE_ACCOUNT_JSON` y al registro del dispositivo. El proyecto Firebase es reemplazable: en el servidor se usa la cuenta de servicio de la empresa en `FCM_SERVICE_ACCOUNT_JSON`, y la app lleva su propio `google-services.json`. La entrega real a un teléfono queda pendiente de verificar. [Avisos](docs/modulos/avisos.md) |
| Spike | Vinculación y lectura por consulta, condicionadas a la configuración del proveedor y al consentimiento. Probado de punta a punta con Health Connect Toolbox y un reloj emulado; queda pendiente validar un reloj físico. El webhook es opcional. [Spike](docs/spike.md) |

## Desarrollo y pruebas

Necesitas Python 3.12. Desde la raíz del backend, prepara el entorno y copia la plantilla para desarrollo local si todavía no tienes un `.env`.

```powershell
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item -LiteralPath '.env.example' -Destination '.env' }
& .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
```

El backend y Alembic cargan `.env` desde ese directorio. Guarda el valor recién generado en `JWT_SECRET`. Sustituye `DATABASE_URL` por la conexión local del servicio `db` de [Docker Compose](docker-compose.yml). Copia el usuario, la clave y el nombre de la base de `POSTGRES_USER`, `POSTGRES_PASSWORD` y `POSTGRES_DB` de ese servicio.

```dotenv
DATABASE_URL=postgresql+asyncpg://USUARIO:CLAVE@127.0.0.1:5432/BASE
DATABASE_SSL=false
ENVIRONMENT=development
```

Sustituye `USUARIO`, `CLAVE` y `BASE` por los datos locales de Compose. El valor predeterminado de `DATABASE_SSL` es `true`; usa `false` para esa base sin TLS.

Inicia la base local y espera a que `docker compose ps db` la muestre saludable.

```powershell
docker compose up -d db
docker compose ps db
```

Con la base local confirmada, aplica las migraciones e inicia la API.

```powershell
& .\.venv\Scripts\python.exe -m alembic upgrade head
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

La API local escucha en `http://127.0.0.1:8000`. Usa `http://127.0.0.1:8000/docs` para desarrollo. El código oculta `/docs` en producción. La [guía local](docs/desarrollo-local.md) explica la precedencia de configuración y los modos de prueba.

En un entorno de pruebas, configura `DATABASE_URL` y `JWT_SECRET` de prueba y desactiva integraciones externas antes de ejecutar:

```powershell
& .\.venv\Scripts\python.exe -m pip install -r requirements-test.txt pytest
& .\.venv\Scripts\python.exe -m pytest -q tests
```

## Despliegue y estado

El [Blueprint de Render](render.yaml) instala dependencias, aplica las migraciones durante el arranque, inicia Uvicorn y comprueba `/ready`. También hay un [Dockerfile](Dockerfile) equivalente: `docker build -t agecare-backend .`. La API usa PostgreSQL y toma todas las claves de variables de entorno; no hay claves en el repositorio (use `.env.example` como plantilla). La [guía de despliegue](docs/despliegue-render.md) lista la configuración.

La base se crea desde cero con `alembic upgrade head`; la última migración es `one_session_20261216`.

## Límites conocidos

- Conteo doble de pasos: la deduplicación de lecturas usa paciente, tipo, instante y fuente. Si Spike entrega una muestra primero redondeada a la hora y después con la hora exacta, se guardan dos filas y el total de pasos del día se infla. No afecta al pulso, al oxígeno ni al sueño. Queda sin corregir por decisión del cierre de la app.
- Pendientes de comprobar en equipos y servicios reales: entrega de FCM, correo transaccional, reloj físico con Spike, la activación del cifrado (depende de `FILE_ENCRYPTION_KEY`) y el texto legal definitivo de términos y privacidad, que debe revisar la empresa.

[Documentación del backend](docs/README.md) · [Repositorio de la app móvil](https://github.com/waltZk8/AgeCare-Frontend)
