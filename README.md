# AgeCare Backend

API para la app móvil AgeCare. Organiza fichas y círculos de apoyo para personas mayores, familiares, cuidadores y médicos. El servidor aplica permisos por cuenta y membresía del círculo.

## Disponible en la API

- Registro, inicio y cierre de sesión, confirmación y recuperación por código, invitaciones y vinculación asistida por QR.
- Fichas y miembros del círculo, resumen, chat y adjuntos, fotos, actividades, bitácora clínica con controles, exámenes, indicaciones y notas, medicación y registro de tomas según el rol.
- Bandeja de avisos, noticias, consultas entre familias y cuidadores, y asistente con contexto autorizado cuando se configura su proveedor.
- Fase 2 del servidor incorporada a `main`. Incluye registro de dispositivos Android, envío FCM HTTP v1, pedido de ayuda, aviso de actividad realizada y consulta de próximas fechas para los recordatorios de la app. [Guía de avisos](docs/modulos/avisos.md)

## Tecnología y estructura

Python, FastAPI y Uvicorn para la API, SQLAlchemy con asyncpg para PostgreSQL y Alembic para migraciones. El correo transaccional usa la API HTTPS de Brevo.

| Ruta | Contenido |
| --- | --- |
| [app/](app/) | Arranque, API v1, configuración, modelos y módulos |
| [alembic/](alembic/) | Migraciones de PostgreSQL |
| [tests/](tests/) | Pruebas de API y servicios con datos ficticios |
| [scripts/](scripts/) | Herramientas de desarrollo y QA local |
| [docs/](docs/README.md) | Guías y alcance |

## Integraciones externas

La API puede arrancar sin habilitar estos proveedores. Cada función depende de la configuración que le corresponde.

| Integración | Estado y uso |
| --- | --- |
| Brevo | Envío opcional de confirmaciones, invitaciones y recuperación. El envío de códigos para altas nuevas requiere un remitente y credenciales válidos. [Correo](docs/modulos/circulo-y-correo.md) |
| NVIDIA | El asistente se habilita con su configuración de servidor y usa el modelo para las consultas que lo requieren. [Asistente](docs/modulos/asistente.md) |
| Gemini | La ingesta opcional de noticias usa Gemini a partir de fuentes RSS. Su activación es independiente de la consulta de las noticias ya publicadas. [Noticias](docs/news_gemini.md) |
| FCM | Envío Android opcional, condicionado a `FCM_SERVICE_ACCOUNT_JSON` y al registro del dispositivo. La entrega real a un teléfono queda pendiente de verificar. [Avisos](docs/modulos/avisos.md) |
| Spike | Vinculación e ingesta opcionales, condicionadas a la configuración del proveedor y al consentimiento. Queda pendiente la validación de un wearable real. [Spike](docs/spike.md) |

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

El [Blueprint de Render](render.yaml) instala dependencias, aplica las migraciones durante el arranque, inicia Uvicorn y comprueba `/ready`. La API usa PostgreSQL. La [guía de despliegue](docs/despliegue-render.md) lista la configuración. El despliegue de la Fase 2 del servidor consta en el registro del proyecto.

Los pedidos de ayuda no constituyen un servicio de emergencias.

[Documentación del backend](docs/README.md) · [Repositorio de la app móvil](https://github.com/waltZk8/AgeCare-Frontend)
