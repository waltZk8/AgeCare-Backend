# Desarrollo local del backend

## Requisitos

Python 3.12 y PostgreSQL. El archivo [docker-compose.yml](../docker-compose.yml) permite iniciar una base PostgreSQL 16 local si Docker ya está disponible; no contiene un servicio API.

Desde la raíz del repositorio, crear un entorno e instalar dependencias:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Completar `.env` con una base exclusivamente local y un `JWT_SECRET` propio de al menos 32 caracteres. Para generar un valor: `python -c "import secrets; print(secrets.token_hex(32))"`. No registrar ese valor en Git ni en capturas. Para PostgreSQL local sin TLS, establecer `DATABASE_SSL=false`; Neon utiliza TLS.

Aplicar migraciones e iniciar:

```powershell
python -m alembic upgrade head
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

API: `http://127.0.0.1:8000`; documentación interactiva: `/docs` en entorno de desarrollo. `/health` verifica el proceso; `/ready` consulta la base.

La confirmación de correo y la IA están deshabilitadas sin configuración del proveedor. Mantenerlas deshabilitadas para pruebas aisladas; no utilizar credenciales de producción ni omitir la verificación en el código publicado.

## Pruebas automáticas

```powershell
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -v
```

Antes de ejecutar, usar `DATABASE_URL` ficticia con formato PostgreSQL y `JWT_SECRET` de prueba; `EMAIL_ENABLED=false` y `AI_ENABLED=false`. Los tests sustituyen las conexiones correspondientes con SQLite y respuestas controladas. La URL ficticia permite cargar Settings, no equivale a disponer de una base PostgreSQL funcionando.

Para revisar DDL sin aplicarlo: `python -m alembic upgrade head --sql`. Ese comando no prueba una migración ejecutada. Para despliegue y proveedores: [Render](despliegue-render.md).
