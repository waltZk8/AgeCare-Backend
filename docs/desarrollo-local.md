# Desarrollo local del backend

Necesitas Python 3.12, PowerShell y PostgreSQL. El [Docker Compose](../docker-compose.yml) inicia PostgreSQL 16 con el servicio `db`. La API se inicia por separado.

## 1. Preparar Python y la configuración

Desde la raíz del backend, con el iniciador de Python para Windows disponible:

```powershell
py -3.12 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item -LiteralPath '.env.example' -Destination '.env' }
& .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
```

Edita el `.env` local. [Settings](../app/core/config.py) lo lee desde el directorio de trabajo, así que ejecuta la API y Alembic desde la raíz del backend.

- Sustituye la `DATABASE_URL` de la plantilla. Para la base de Compose, toma `POSTGRES_USER`, `POSTGRES_PASSWORD` y `POSTGRES_DB` del servicio `db`. Su puerto publicado es 5432. Si usas otra instancia local, ajusta los datos de conexión.
- Usa `DATABASE_SSL=false` para el contenedor local sin TLS. El valor predeterminado del código es `true`.
- Guarda el valor generado en `JWT_SECRET`. El servidor exige al menos 32 caracteres. Mantén ese valor fuera de Git, capturas y mensajes.
- Usa `ENVIRONMENT=development` para la receta local. Las variables de entorno del proceso prevalecen sobre `.env`. Si tu terminal tiene configuración de otro entorno, abre una nueva sesión sin esos valores antes de arrancar o migrar.

```dotenv
DATABASE_URL=postgresql+asyncpg://USUARIO:CLAVE@127.0.0.1:5432/BASE
DATABASE_SSL=false
ENVIRONMENT=development
```

Reemplaza `USUARIO`, `CLAVE` y `BASE` con los datos de `db`, y completa `JWT_SECRET` con el valor generado.

## 2. Iniciar la base y la API

Con Docker en ejecución:

```powershell
docker compose up -d db
docker compose ps db
```

Cuando `db` esté saludable, confirma que `DATABASE_URL` apunta a la base local y ejecuta:

```powershell
& .\.venv\Scripts\python.exe -m alembic upgrade head
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

La API escucha en `http://127.0.0.1:8000`. `/health` comprueba el proceso y `/ready` consulta PostgreSQL. Usa `http://127.0.0.1:8000/docs` para desarrollo. Por código, `/docs` y `/redoc` están habilitados fuera de producción, incluido staging.

El correo requiere configuración de Brevo. Con el envío desactivado, puedes usar datos ficticios ya confirmados mediante el [arnés de QA](../scripts/local_qa/run_local_qa.ps1).

## Pruebas

Usa un entorno aislado con `DATABASE_URL` y `JWT_SECRET` de prueba. Deja desactivados `EMAIL_ENABLED`, `AI_ENABLED`, `PUSH_ENABLED`, `SPIKE_ENABLED`, `NEWS_INGEST_ENABLED` y `CONSOLE_INTEGRATION_ENABLED`, y deja vacía `FCM_SERVICE_ACCOUNT_JSON`. Según el módulo, las pruebas usan SQLite, datos ficticios o transportes sustituidos. El escenario de Spike que requiere PostgreSQL 16 se habilita mediante `SPIKE_TEST_POSTGRES_DSN` con una base desechable y migrada.

```powershell
& .\.venv\Scripts\python.exe -m pip install -r requirements-test.txt pytest
& .\.venv\Scripts\python.exe -m pytest -q tests
```

Para revisar el SQL sin aplicarlo, usa `python -m alembic upgrade head --sql` desde el entorno virtual. [Despliegue y proveedores](despliegue-render.md)
