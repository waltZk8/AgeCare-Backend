# Despliegue del backend en Render

Configuración del piloto conectado, revisada documentalmente el 17/10/2026. El [render.yaml](../render.yaml) conserva una configuración de creación por Blueprint; el servicio existente puede tener variables privadas adicionales. No se presupone que sus valores actuales coincidan con los predeterminados del archivo.

## Servicio

- Repositorio: `waltZk8/AgeCare-Backend`; rama publicada: `main`.
- Runtime: Python; raíz del repositorio.
- Build: `pip install -r requirements.txt`.
- Inicio: `python -m alembic upgrade head && python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
- Comprobación de salud: `/ready`.
- Base PostgreSQL: Neon, mediante asyncpg y TLS.

La configuración versionada usa plan Free y región Ohio. No cambiar planes ni aprovisionar servicios desde esta guía. Una migración fallida debe detener el inicio; no borrar tablas ni ejecutar un downgrade sobre datos existentes como solución automática.

## Variables privadas

| Variable | Uso |
|---|---|
| `DATABASE_URL`, `DATABASE_SSL` | Conexión PostgreSQL; SSL habilitado en Neon |
| `JWT_SECRET` | Secreto aleatorio de al menos 32 caracteres |
| `ENVIRONMENT`, `DEBUG` | Entorno y diagnóstico; evitar depuración con datos sensibles |
| `CORS_ORIGINS` | Orígenes concretos autorizados; no utilizar comodines |
| `AI_ENABLED`, `AI_MODEL`, `NVIDIA_API_KEY` | Habilitación, identificador del modelo y credencial de NVIDIA |
| `AI_TIMEOUT_SECONDS` | Espera total de IA, 60 s por defecto y rango 10–120 |
| `EMAIL_ENABLED`, `BREVO_API_KEY`, `EMAIL_FROM` | Correo mediante API HTTPS y remitente habilitado en Brevo |
| `APP_PUBLIC_URL` | Origen HTTPS de la web, sin ruta ni credenciales |

Copiar nombres y formatos desde [config.py](../app/core/config.py) y [.env.example](../.env.example), completando también las variables de correo cuando corresponda. No mostrar valores privados en capturas.

El modelo se define en el servidor; no se incluye una clave NVIDIA en la web. Para el identificador Nemotron contemplado por el código se desactiva el razonamiento extendido y se exige contenido final. Ver [assistant_router.py](../app/features/assistant_router.py). El contexto actual incluye ficha, hasta 20 controles y hasta 20 actividades de los próximos siete días; no equivale a una historia clínica completa.

## Comprobación de una publicación

1. Confirmar el PR, la rama y el commit que se desplegarán; revisar las migraciones y su dependencia.
2. Esperar fin del despliegue y revisar logs de Alembic/Uvicorn, sin compartir secretos.
3. Comprobar `/health` y `/ready`; luego rutas y recorridos afectados con cuentas ficticias autorizadas y ajenas.
4. Para correo, revisar el diagnóstico de configuración y comprobar el mensaje realmente recibido. Una respuesta aceptada por Brevo no garantiza entrega en bandeja.
5. Publicar la interfaz dependiente después de comprobar su API. El proxy de Vercel mantiene las consultas en el origen de la web.

Recuperación de contraseña, revocación persistente, push y módulos clínicos completos siguen pendientes. Login, confirmación de correo, invitaciones, chat, fotos, controles, marketplace y rutina ya forman parte de la línea publicada. Consultar [estado y evidencia](estado-y-evidencia.md).

Pulsera y Docker API/base permanecen en el [PR #10](https://github.com/waltZk8/AgeCare-Backend/pull/10) en borrador; esta revisión documental no los habilita.
